"""Deterministic schedule resolution, manual validation, and resolved layout tests."""

from __future__ import annotations

import math

import pytest

from dornkirk.tournament_plan import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    ManualBoard,
    ManualOptions,
    PlanPlayer,
    PlanValidationError,
    RatingGroupingConfig,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyRef,
    TournamentPlan,
    emit_plan_toml,
    parse_plan_json,
    parse_plan_toml,
    resolve_plan,
    serialize_plan_json,
)
from tests.plan.helpers import base_plan, base_players, rating_players

SELECTOR_TOML = """plan_version = 1

[tournament]
name = "Selector Cup"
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


def _single_division_plan(
    options: ManualOptions | SeededRandomOptions | FutureStrategyOptions,
    *,
    strategy: StrategyRef = MANUAL_STRATEGY,
    players: tuple[PlanPlayer, ...] = (),
    planned_rounds: int = 1,
) -> TournamentPlan:
    roster = players if players else base_players()[:3]
    keys = tuple(player.key for player in roster)
    return base_plan(
        players=roster,
        planned_rounds=planned_rounds,
        grouping=ExplicitGroupingConfig(divisions=(ExplicitDivisionConfig("open", "Open", keys),)),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, planned_rounds),)),
                    strategy=strategy,
                    options=options,
                ),
            )
        ),
    )


def test_schedule_ranges_and_resolution_cover_every_division_round() -> None:
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(3, 4),)),
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(seed=5),
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(3, 4),)),
                strategy=StrategyRef("koth", "1"),
                options=FutureStrategyOptions({"base_round": 2}),
            ),
        )
    )
    plan = base_plan(planned_rounds=4, schedule=schedule)
    resolved = resolve_plan(plan)

    assert [item.division_key for item in resolved.schedule] == ["open", "intermediate"]
    for division_schedule in resolved.schedule:
        assert [policy.round_number for policy in division_schedule.rounds] == [1, 2, 3, 4]
    assert resolved.policy_for("open", 1).strategy == ROUND_ROBIN_STRATEGY
    assert resolved.policy_for("open", 2).strategy == ROUND_ROBIN_STRATEGY
    assert resolved.policy_for("open", 3).options == SeededRandomOptions(seed=5)
    assert resolved.policy_for("open", 4).options == SeededRandomOptions(seed=5)
    assert resolved.policy_for("intermediate", 3).strategy == StrategyRef("koth", "1")
    assert resolved.policy_for("intermediate", 4).strategy == StrategyRef("koth", "1")
    assert set(resolved.schedule_by_division) == {"open", "intermediate"}


@pytest.mark.parametrize(
    "selector",
    ['"1-2"', "[1, 2]", '"1,2"', '[1, "2"]', '[1, "2-2"]', '"all"'],
)
def test_round_selector_accepts_lists_ranges_and_all(selector: str) -> None:
    plan = parse_plan_toml(SELECTOR_TOML.replace('rounds = "1-2"', f"rounds = {selector}"))
    entry = plan.schedule.entries[0]

    if selector == '"all"':
        assert entry.rounds == RoundSelector.every_round()
        assert entry.rounds.resolve(2) == (1, 2)
    else:
        assert entry.rounds.ranges == (RoundRange(1, 2),)
        assert entry.rounds.resolve(2) == (1, 2)


@pytest.mark.parametrize(
    "selector",
    [
        '"1-3"',
        '"0-1"',
        '"2-1"',
        '"1-2,2-2"',
        '"1-2,"',
        '""',
        "[]",
        "true",
        '"1-2,x"',
        "[1, true]",
        "{ start = 1, end = 2 }",
    ],
)
def test_round_selector_rejects_invalid_values(selector: str) -> None:
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(SELECTOR_TOML.replace('rounds = "1-2"', f"rounds = {selector}"))

    assert exc_info.value.path.startswith("schedule[0].rounds")


def test_round_selector_model_validation_and_merging() -> None:
    assert RoundSelector(ranges=(RoundRange(2, 3), RoundRange(1, 1))).ranges == (RoundRange(1, 3),)

    with pytest.raises(PlanValidationError):
        RoundRange(3, 2)
    with pytest.raises(PlanValidationError):
        RoundSelector(ranges=())
    with pytest.raises(PlanValidationError):
        RoundSelector(all_rounds=True, ranges=(RoundRange(1, 1),))
    with pytest.raises(PlanValidationError) as exc_info:
        RoundSelector(ranges=(RoundRange(1, 2), RoundRange(2, 3)))
    assert "overlap" in exc_info.value.message
    with pytest.raises(PlanValidationError):
        RoundSelector(ranges=(RoundRange(1, 3),)).resolve(2)
    assert RoundSelector.every_round().resolve(3) == (1, 2, 3)


def test_all_division_default_and_named_overrides() -> None:
    open_players = base_players()[:3]
    intermediate_players = base_players()[3:]
    grouping = ExplicitGroupingConfig(
        divisions=(
            ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
            ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
        )
    )
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(ManualBoard(("alice", "bob"), "bob"),),
                    byes=("cara",),
                ),
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(seed=42),
            ),
        )
    )
    plan = base_plan(
        players=open_players + intermediate_players,
        planned_rounds=2,
        grouping=grouping,
        schedule=schedule,
    )
    resolved = resolve_plan(plan)

    assert resolved.policy_for("open", 1).strategy == ROUND_ROBIN_STRATEGY
    assert resolved.policy_for("intermediate", 1).strategy == ROUND_ROBIN_STRATEGY
    manual = resolved.policy_for("open", 2)
    assert manual.options == ManualOptions(
        boards=(ManualBoard(("alice", "bob"), "bob"),),
        byes=("cara",),
    )
    seeded = resolved.policy_for("intermediate", 2)
    assert seeded.options == SeededRandomOptions(seed=42)
    assert resolved.players_by_key["cara"].display_number == 3
    assert resolved.division_key_by_player["eve"] == "intermediate"


def test_schedule_rejects_overlaps_gaps_unknown_division_and_out_of_range() -> None:
    overlap_schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
        )
    )
    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(base_plan(planned_rounds=2, schedule=overlap_schedule))
    assert exc_info.value.path.startswith("schedule[")
    assert "overlaps division 'open' round 2" in exc_info.value.message

    gap_schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
        )
    )
    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(base_plan(planned_rounds=2, schedule=gap_schedule))
    assert exc_info.value.path == "schedule"
    assert "does not cover" in exc_info.value.message
    assert "division 'open' round 2" in exc_info.value.message

    unknown_schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key="missing",
                rounds=RoundSelector.every_round(),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
        )
    )
    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(base_plan(planned_rounds=2, schedule=unknown_schedule))
    assert exc_info.value.path == "schedule[0].division"
    assert "unknown division key 'missing'" in exc_info.value.message

    out_of_range_schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 3),)),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
        )
    )
    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(base_plan(planned_rounds=2, schedule=out_of_range_schedule))
    assert exc_info.value.path == "schedule[0].rounds"
    assert "exceeds planned_rounds" in exc_info.value.message


def test_parsed_plan_rejects_schedule_coverage_gap_and_overlap() -> None:
    missing_round = SELECTOR_TOML.replace('rounds = "1-2"', 'rounds = "1"')
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(missing_round)
    assert exc_info.value.path == "schedule"
    assert "does not cover" in exc_info.value.message

    overlap = (
        SELECTOR_TOML
        + """
[[schedule]]
division = "open"
rounds = [2]
strategy = "round_robin"
"""
    )
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(overlap)
    assert exc_info.value.path.startswith("schedule[")
    assert "overlaps" in exc_info.value.message

    unknown = SELECTOR_TOML.replace('division = "all"', 'division = "missing"')
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(unknown)
    assert exc_info.value.path == "schedule[0].division"
    assert "unknown division key" in exc_info.value.message


def test_manual_policy_resolves_valid_odd_and_even_rosters() -> None:
    odd_plan = _single_division_plan(
        ManualOptions(
            boards=(ManualBoard(("alice", "bob"), "bob"),),
            byes=("cara",),
        )
    )
    even_plan = _single_division_plan(
        ManualOptions(boards=(ManualBoard(("alice", "bob"), "alice"),)),
        players=base_players()[:2],
    )

    odd_policy = resolve_plan(odd_plan).policy_for("open", 1)
    even_policy = resolve_plan(even_plan).policy_for("open", 1)

    assert odd_policy.options == ManualOptions(
        boards=(ManualBoard(("alice", "bob"), "bob"),),
        byes=("cara",),
    )
    assert even_policy.options == ManualOptions(boards=(ManualBoard(("alice", "bob"), "alice"),))


@pytest.mark.parametrize(
    ("options", "players", "path_fragment", "message_fragment"),
    [
        (
            ManualOptions(boards=(ManualBoard(("alice", "zed"), "alice"),)),
            base_players()[:3],
            "schedule[0].options.boards[0].players",
            "not in division 'open'",
        ),
        (
            ManualOptions(
                boards=(ManualBoard(("alice", "bob"), "alice"),),
                byes=("zed",),
            ),
            base_players()[:3],
            "schedule[0].options.byes[0]",
            "not in division 'open'",
        ),
        (
            ManualOptions(boards=(ManualBoard(("alice", "alice"), "alice"),)),
            base_players()[:3],
            "schedule[0].options.boards[0].players",
            "cannot be paired with themselves",
        ),
        (
            ManualOptions(boards=(ManualBoard(("alice", "bob"), "cara"),)),
            base_players()[:3],
            "schedule[0].options.boards[0].first_player",
            "first player",
        ),
        (
            ManualOptions(
                boards=(
                    ManualBoard(("alice", "bob"), "alice"),
                    ManualBoard(("alice", "cara"), "alice"),
                ),
                byes=("dan",),
            ),
            base_players()[:4],
            "schedule[0].options.boards[1].players",
            "appears more than once",
        ),
        (
            ManualOptions(
                boards=(ManualBoard(("alice", "bob"), "alice"),),
                byes=("alice",),
            ),
            base_players()[:3],
            "schedule[0].options.byes[0]",
            "appears more than once",
        ),
        (
            ManualOptions(
                boards=(ManualBoard(("alice", "bob"), "alice"),),
                byes=("cara", "cara"),
            ),
            base_players()[:3],
            "schedule[0].options.byes[1]",
            "appears more than once",
        ),
        (
            ManualOptions(boards=(ManualBoard(("alice", "bob"), "alice"),)),
            base_players()[:3],
            "schedule[0].options",
            "must cover every player exactly once",
        ),
        (
            ManualOptions(byes=("alice", "bob")),
            base_players()[:2],
            "schedule[0].options.byes",
            "requires exactly 0 bye(s)",
        ),
    ],
)
def test_manual_policy_validation_errors(
    options: ManualOptions,
    players: tuple[PlanPlayer, ...],
    path_fragment: str,
    message_fragment: str,
) -> None:
    plan = _single_division_plan(options, players=players)

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(plan)

    assert exc_info.value.path == path_fragment
    assert message_fragment in exc_info.value.message


def test_manual_entry_for_all_divisions_validates_each_roster() -> None:
    players = base_players()
    grouping = ExplicitGroupingConfig(
        divisions=(
            ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
            ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
        )
    )
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector.every_round(),
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(ManualBoard(("alice", "bob"), "alice"),),
                    byes=("cara",),
                ),
            ),
        )
    )
    plan = base_plan(players=players, planned_rounds=1, grouping=grouping, schedule=schedule)

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_plan(plan)

    assert exc_info.value.path == "schedule[0].options.boards[0].players"
    assert "division 'intermediate'" in exc_info.value.message


def test_seeded_random_seed_options_are_optional_and_roundtrip() -> None:
    for seed in (None, 42, -7):
        plan = _single_division_plan(
            SeededRandomOptions(seed=seed),
            strategy=SEEDED_RANDOM_STRATEGY,
        )
        resolved = resolve_plan(plan)
        assert resolved.policy_for("open", 1).options == SeededRandomOptions(seed=seed)
        assert parse_plan_toml(emit_plan_toml(plan)) == plan
        assert parse_plan_json(serialize_plan_json(plan)) == plan

    with pytest.raises(PlanValidationError):
        SeededRandomOptions(seed=True)
    with pytest.raises(PlanValidationError):
        SeededRandomOptions(seed="5")  # type: ignore[arg-type]


def test_future_strategy_options_are_preserved_and_validated() -> None:
    future = FutureStrategyOptions(
        {
            "base_round": 8,
            "nested": {"pairing": "koth", "weights": (1, 2.5, True)},
        }
    )
    plan = _single_division_plan(future, strategy=StrategyRef("koth", "1"))
    resolved = resolve_plan(plan)
    policy = resolved.policy_for("open", 1)

    assert policy.strategy == StrategyRef("koth", "1")
    assert policy.options == future
    assert parse_plan_toml(emit_plan_toml(plan)) == plan
    assert parse_plan_json(serialize_plan_json(plan)) == plan

    with pytest.raises(PlanValidationError):
        FutureStrategyOptions({"bad": object()})  # type: ignore[dict-item]
    with pytest.raises(PlanValidationError):
        FutureStrategyOptions({"bad": math.inf})

    bad_options = SELECTOR_TOML.replace(
        'strategy = "round_robin"',
        'strategy = "manual"\noptions = { seed = 42 }',
    ).replace('rounds = "1-2"', 'rounds = "1-2"')
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(bad_options)
    assert exc_info.value.path == "schedule[0].options.seed"


def test_schedule_entry_validates_strategy_and_options_pairing() -> None:
    rounds = RoundSelector(ranges=(RoundRange(1, 1),))

    with pytest.raises(PlanValidationError) as exc_info:
        ScheduleEntry(
            division_key="open",
            rounds=rounds,
            strategy=StrategyRef("manual", "1"),
            options=RoundRobinOptions(),
        )
    assert exc_info.value.path == "schedule.options"

    with pytest.raises(PlanValidationError) as exc_info:
        ScheduleEntry(
            division_key="open",
            rounds=rounds,
            strategy=StrategyRef("koth", "1"),
            options=ManualOptions(),
        )
    assert exc_info.value.path == "schedule.options"

    with pytest.raises(PlanValidationError) as exc_info:
        ScheduleEntry(
            division_key="open",
            rounds=rounds,
            strategy=StrategyRef("round_robin", "2"),
            options=RoundRobinOptions(),
        )
    assert exc_info.value.path == "schedule.strategy_version"

    with pytest.raises(PlanValidationError):
        ScheduleEntry(
            division_key="",
            rounds=rounds,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
        )


def test_resolved_layout_is_deterministic_idempotent_and_complete() -> None:
    plan = base_plan(
        players=rating_players(5),
        planned_rounds=2,
        grouping=RatingGroupingConfig(group_size=2),
    )
    first = resolve_plan(plan)
    second = resolve_plan(plan)

    assert first == second
    assert first.plan == plan
    assert [division.key for division in first.divisions] == [
        "division-1",
        "division-2",
    ]
    assert [division.order for division in first.divisions] == [1, 2]
    assert first.players_by_key["p01"].display_number == 1
    assert first.division_key_by_player["p01"] == "division-1"
    assert set(first.divisions_by_key) == {"division-1", "division-2"}
    assert len(first.schedule) == 2
    for division in first.divisions:
        division_schedule = first.schedule_by_division[division.key]
        assert [policy.round_number for policy in division_schedule.rounds] == [1, 2]
        for round_number in (1, 2):
            assert first.policy_for(division.key, round_number).strategy == ROUND_ROBIN_STRATEGY

    with pytest.raises(PlanValidationError) as exc_info:
        first.policy_for("missing", 1)
    assert "unknown resolved division key" in exc_info.value.message

    with pytest.raises(PlanValidationError) as exc_info:
        first.policy_for("division-1", 3)
    assert "round 3 is not planned" in exc_info.value.message


def test_schedule_entries_without_options_default_for_baseline_strategies() -> None:
    text = SELECTOR_TOML.replace(
        'strategy = "round_robin"',
        'strategy = "seeded_random"',
    )
    plan = parse_plan_toml(text)
    assert plan.schedule.entries[0].options == SeededRandomOptions(seed=None)

    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(
            SELECTOR_TOML.replace(
                'strategy = "round_robin"',
                'strategy = "manual"',
            )
        )
    assert exc_info.value.path == "schedule[0].options"
    assert "must cover every player" in exc_info.value.message


def test_plan_excludes_simulation_fields_and_unknown_strategies_are_data_only() -> None:
    plan = _single_division_plan(
        FutureStrategyOptions({"base_round": 1}),
        strategy=StrategyRef("future_strategy", "3"),
    )
    mapping = serialize_plan_json(plan)

    for forbidden in ("results", "dummy", "seed_script", "simulation"):
        assert forbidden not in mapping

    resolved = resolve_plan(plan)
    assert resolved.policy_for("open", 1).strategy == StrategyRef("future_strategy", "3")
