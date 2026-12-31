"""Parsing, validation, canonical JSON, and deterministic TOML tests."""

from __future__ import annotations

import hashlib
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from dornkirk.tournament_plan import (
    MANUAL_STRATEGY,
    PLAN_VERSION,
    SEEDED_RANDOM_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    ManualBoard,
    ManualOptions,
    PlanParseError,
    PlanPlayer,
    PlanValidationError,
    PlayerDetails,
    RatingGroupingConfig,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyRef,
    emit_plan_toml,
    load_plan_toml,
    parse_plan_json,
    parse_plan_toml,
    plan_digest,
    serialize_plan_json,
)
from tests.plan.helpers import base_plan, make_player

VALID_TOML = """plan_version = 1

[tournament]
name = "Spring Open"
planned_rounds = 2
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "alice"
name = "Alice"
wespa_id = "W1"
rating = 1800
country = "USA"

[[players]]
key = "bob"
name = "Bob"
wespa_id = "W2"
rating = 1700
country = "GBR"

[[players]]
key = "cara"
name = "Cara"
wespa_id = "W3"
rating = 1600
country = "NZL"

[[players]]
key = "dan"
name = "Dan"
wespa_id = "W4"
rating = 1500
country = "AUS"

[[players]]
key = "eve"
name = "Eve"
wespa_id = "W5"
rating = 1400
country = "CAN"

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["alice", "bob", "cara"]

[[grouping.divisions]]
key = "intermediate"
name = "Intermediate"
players = ["dan", "eve"]

[[schedule]]
division = "all"
rounds = "1-2"
strategy = "round_robin"
"""

EXPLICIT_BLOCK = """[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["alice", "bob", "cara"]

[[grouping.divisions]]
key = "intermediate"
name = "Intermediate"
players = ["dan", "eve"]"""


def _mutate(old: str, new: str, text: str = VALID_TOML) -> str:
    assert old in text, f"mutation source not found: {old!r}"
    return text.replace(old, new, 1)


def test_parse_valid_toml_matches_model_and_is_frozen() -> None:
    plan = parse_plan_toml(VALID_TOML)

    assert plan == base_plan()
    assert plan.plan_version == PLAN_VERSION
    assert plan.default_bye_spread == 100
    assert plan.default_forfeit_spread == -100

    with pytest.raises(FrozenInstanceError):
        plan.name = "Other"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        plan.players[0].details.name = "Other"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("old", "new", "path", "fragment"),
    [
        ("plan_version = 1", "plan_version = 2", "plan_version", "unsupported plan version 2"),
        ("plan_version = 1", 'plan_version = "1"', "plan_version", "integer"),
        ("plan_version = 1\n", "", "plan_version", "missing required"),
        ("[tournament]", "[tournament]\nextra = 1", "tournament.extra", "unknown field"),
        ("plan_version = 1", "plan_version = 1\nextra = true", "extra", "unknown field"),
        ('name = "Spring Open"\n', "", "tournament.name", "missing required"),
        ("planned_rounds = 2", "planned_rounds = 0", "tournament.planned_rounds", "positive"),
        ("planned_rounds = 2", 'planned_rounds = "2"', "tournament.planned_rounds", "integer"),
        (
            'ruleset = { identifier = "wespa", version = "0.1" }',
            'ruleset = { identifier = "wespa" }',
            "tournament.ruleset.version",
            "missing required",
        ),
        (
            'ruleset = { identifier = "wespa", version = "0.1" }',
            'ruleset = { identifier = "wespa", version = "0.1", extra = 1 }',
            "tournament.ruleset.extra",
            "unknown field",
        ),
        (
            "planned_rounds = 2",
            "planned_rounds = 2\ndefault_bye_spread = true",
            "tournament.default_bye_spread",
            "integer",
        ),
        (
            "planned_rounds = 2",
            "planned_rounds = 2\ndefault_forfeit_spread = 1.5",
            "tournament.default_forfeit_spread",
            "integer",
        ),
        ("rating = 1800", "rating = -1", "players[0].rating", "non-negative"),
        ('country = "USA"', "country = true", "players[0].country", "string"),
        ('wespa_id = "W1"', 'wespa_id = ""', "players[0].wespa_id", "empty"),
        ('key = "bob"', 'key = "alice"', "players[1].key", "duplicate player key"),
        (
            'wespa_id = "W2"',
            'wespa_id = "W1"',
            "players[1].wespa_id",
            "duplicate WESPA id",
        ),
        ('key = "alice"', 'key = "alice"\nunknown = 1', "players[0].unknown", "unknown field"),
        (
            '[grouping]\nmode = "explicit"',
            '[grouping]\nmode = "swiss"',
            "grouping.mode",
            "unsupported",
        ),
        (
            '[grouping]\nmode = "explicit"',
            '[grouping]\nmode = "explicit"\ngroup_size = 4',
            "grouping.group_size",
            "unknown field",
        ),
        ('key = "open"', 'key = "intermediate"', "grouping.divisions[1].key", "duplicate"),
        (
            'name = "Intermediate"',
            'name = "open"',
            "grouping.divisions[1].name",
            "duplicate division name",
        ),
        (
            'players = ["dan", "eve"]',
            "players = []",
            "grouping.divisions[1].players",
            "at least one",
        ),
        (
            "[[schedule]]",
            "[[schedule]]\nunknown = 1",
            "schedule[0].unknown",
            "unknown field",
        ),
        ('rounds = "1-2"', 'rounds = "1-3"', "schedule[0].rounds", "exceeds planned_rounds"),
        (
            'strategy = "round_robin"',
            'strategy = "round_robin"\noptions = { seed = 1 }',
            "schedule[0].options.seed",
            "unknown field",
        ),
        (
            'strategy = "round_robin"',
            'strategy = "round_robin"\nstrategy_version = "2"',
            "schedule[0].strategy_version",
            "unsupported version",
        ),
        (
            'strategy = "round_robin"',
            'strategy = "seeded_random"\noptions = { seed = true }',
            "schedule[0].options.seed",
            "integer",
        ),
        (
            'strategy = "round_robin"',
            'strategy = "manual"\n'
            'options = { boards = [{ players = ["alice"], first_player = "alice" }] }',
            "schedule[0].options.boards[0].players",
            "exactly two",
        ),
        (
            'strategy = "round_robin"',
            'strategy = "manual"\noptions = { byes = ["alice", "alice"] }',
            "schedule[0].options.byes[1]",
            "appears more than once",
        ),
    ],
)
def test_parser_validation_error_paths(old: str, new: str, path: str, fragment: str) -> None:
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(_mutate(old, new))

    assert exc_info.value.path == path
    assert fragment in exc_info.value.message
    assert path in str(exc_info.value)


def test_toml_syntax_error_is_wrapped_as_parse_error() -> None:
    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_toml("plan_version = [")

    assert exc_info.value.path == "<toml>"
    assert "invalid TOML" in exc_info.value.message


def test_duplicate_toml_key_is_wrapped_as_parse_error() -> None:
    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_toml(_mutate('name = "Spring Open"', 'name = "Spring Open"\nname = "Again"'))

    assert exc_info.value.path == "<toml>"


def test_rating_grouping_toml_defaults_and_validation() -> None:
    rating_block = """[grouping]
mode = "rating"
group_size = 2
name_prefix = "Group\""""
    text = _mutate(EXPLICIT_BLOCK, rating_block)
    plan = parse_plan_toml(text)

    assert plan.grouping == RatingGroupingConfig(
        group_size=2, merge_remainder=True, name_prefix="Group"
    )

    for replacement in (
        ("group_size = 2", "group_size = 0"),
        ("group_size = 2", "group_size = true"),
        ("group_size = 2", 'group_size = "2"'),
        ('name_prefix = "Group"', 'name_prefix = ""'),
    ):
        with pytest.raises(PlanValidationError):
            parse_plan_toml(_mutate(*replacement, text=text))

    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(
            _mutate(
                'name_prefix = "Group"',
                'name_prefix = "Group"\nmerge_remainder = "yes"',
                text=text,
            )
        )
    assert exc_info.value.path == "grouping.merge_remainder"


def test_manual_seeded_and_future_strategy_toml_and_json_roundtrip() -> None:
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                strategy=StrategyRef("round_robin", "1"),
                options=RoundRobinOptions(),
            ),
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(3, 3),)),
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(ManualBoard(("alice", "bob"), "bob"),),
                    byes=("cara",),
                ),
            ),
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(4, 4),)),
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(seed=17),
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(3, 3),)),
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(ManualBoard(("dan", "eve"), "eve"),),
                ),
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(4, 4),)),
                strategy=StrategyRef("koth", "0.9"),
                options=FutureStrategyOptions(
                    {"base_round": 2, "nested": {"values": (1, "two"), "flag": True}}
                ),
            ),
        )
    )
    plan = base_plan(
        planned_rounds=4,
        grouping=ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
                ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
            )
        ),
        schedule=schedule,
    )

    toml_text = emit_plan_toml(plan)
    toml_plan = parse_plan_toml(toml_text)
    json_text = serialize_plan_json(plan)
    json_plan = parse_plan_json(json_text)

    assert toml_plan == plan
    assert json_plan == plan
    assert plan_digest(toml_plan) == plan_digest(json_plan) == plan_digest(plan)


def test_canonical_json_and_toml_are_deterministic_and_hashable() -> None:
    future_schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                strategy=StrategyRef("koth", "1"),
                options=FutureStrategyOptions(
                    {
                        "base_round": 8,
                        "nested": {"z": (1, 2), "a": "value"},
                        "array": ({"k": "v"},),
                    }
                ),
            ),
            ScheduleEntry(
                division_key=None,
                rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                strategy=StrategyRef("round_robin", "1"),
                options=RoundRobinOptions(),
            ),
        )
    )
    grouping = ExplicitGroupingConfig(
        divisions=(ExplicitDivisionConfig("open", "Open", ("alice", "bob")),)
    )
    players = (
        make_player("bob", "Bob", rating=1700),
        make_player("alice", "Alice", rating=1800),
    )
    first = base_plan(
        players=players,
        planned_rounds=2,
        grouping=grouping,
        schedule=future_schedule,
    )
    second = base_plan(
        players=tuple(reversed(players)),
        planned_rounds=2,
        grouping=grouping,
        schedule=ScheduleConfig(entries=tuple(reversed(future_schedule.entries))),
    )

    assert first == second
    first_json = serialize_plan_json(first)
    assert first_json == serialize_plan_json(second)
    assert plan_digest(first) == plan_digest(second)
    assert plan_digest(first) == hashlib.sha256(first_json.encode("utf-8")).hexdigest()
    assert ": " not in first_json
    assert first_json == json.dumps(
        json.loads(first_json),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )

    first_toml = emit_plan_toml(first)
    assert first_toml == emit_plan_toml(second)
    for expected in (
        "plan_version = 1",
        "[tournament]",
        "[[players]]",
        "[grouping]",
        "[[schedule]]",
        "[schedule.options.nested]",
    ):
        assert expected in first_toml
    parsed = parse_plan_toml(first_toml)
    assert parsed == first
    assert plan_digest(parsed) == plan_digest(first)


def test_escaping_unicode_nested_options_and_quoted_toml_keys_roundtrip() -> None:
    players = (
        PlanPlayer(
            key='p "one" two',
            details=PlayerDetails(
                name='Zoë "Z" O\'Neil\nSecond line',
                wespa_id="W-é",
                rating=1234,
                country="Côte d'Ivoire",
            ),
        ),
        make_player("p.two", "Second", rating=1000),
    )
    grouping = ExplicitGroupingConfig(
        divisions=(ExplicitDivisionConfig("div.one two", 'Division "Ü"', ('p "one" two', "p.two")),)
    )
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key="div.one two",
                rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                strategy=StrategyRef("future.custom", "1"),
                options=FutureStrategyOptions(
                    {
                        "a.b": {"nested key": "line\nbreak", "empty": {}},
                        "items": ({"x": 1}, True, "s", 1.5),
                        "unicode": "✓",
                    }
                ),
            ),
        )
    )
    plan = base_plan(
        players=players,
        planned_rounds=1,
        grouping=grouping,
        schedule=schedule,
    )

    toml_text = emit_plan_toml(plan)
    json_text = serialize_plan_json(plan)
    assert parse_plan_toml(toml_text) == plan
    assert parse_plan_json(json_text) == plan
    assert plan_digest(parse_plan_toml(toml_text)) == plan_digest(plan)


def test_load_plan_toml_reads_file_and_reports_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "plan.toml"
    path.write_text(VALID_TOML, encoding="utf-8")

    assert load_plan_toml(path) == base_plan()
    assert load_plan_toml(str(path)) == base_plan()

    with pytest.raises(PlanParseError) as exc_info:
        load_plan_toml(tmp_path / "missing.toml")
    assert "cannot read TOML plan" in exc_info.value.message


def test_json_parse_errors_are_typed() -> None:
    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_json("{")
    assert exc_info.value.path == "<json>"
    assert "invalid JSON" in exc_info.value.message

    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_json('{"plan_version": 1, "plan_version": 1}')
    assert "duplicate JSON object key" in exc_info.value.message

    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_json('{"plan_version": NaN}')
    assert "non-finite" in exc_info.value.message

    with pytest.raises(PlanValidationError) as validation_exc:
        parse_plan_json("[]")
    assert validation_exc.value.path == "<plan>"

    version_two = json.loads(serialize_plan_json(base_plan()))
    version_two["plan_version"] = 2
    with pytest.raises(PlanValidationError) as version_exc:
        parse_plan_json(json.dumps(version_two))
    assert version_exc.value.path == "plan_version"
    assert "unsupported plan version 2" in version_exc.value.message


def test_duplicate_case_insensitive_player_names_are_allowed_and_roundtrip() -> None:
    text = _mutate('name = "Bob"', 'name = "alice"')
    plan = parse_plan_toml(text)

    assert [player.key for player in plan.players] == ["alice", "bob", "cara", "dan", "eve"]
    assert plan.players[0].details.name == "Alice"
    assert plan.players[1].details.name == "alice"
    assert parse_plan_toml(emit_plan_toml(plan)) == plan
    assert parse_plan_json(serialize_plan_json(plan)) == plan
    assert plan_digest(parse_plan_toml(emit_plan_toml(plan))) == plan_digest(plan)


def test_explicit_grouping_parser_rejects_duplicate_player_references() -> None:
    text = _mutate('players = ["dan", "eve"]', 'players = ["dan", "alice"]')

    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(text)

    assert exc_info.value.path == "grouping.divisions[1].players[1]"
    assert "already assigned" in exc_info.value.message


def test_explicit_grouping_parser_rejects_unknown_player_reference() -> None:
    text = _mutate('players = ["dan", "eve"]', 'players = ["dan", "zed"]')

    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(text)

    assert exc_info.value.path == "grouping.divisions[1].players[1]"
    assert "unknown player key" in exc_info.value.message
