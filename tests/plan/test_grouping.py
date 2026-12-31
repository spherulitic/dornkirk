"""Deterministic grouping resolution tests for rating and explicit modes."""

from __future__ import annotations

import pytest

from dornkirk.tournament_plan import (
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    PlanValidationError,
    PlayerDetails,
    RatingGroupingConfig,
    emit_plan_toml,
    parse_plan_json,
    parse_plan_toml,
    resolve_explicit_grouping,
    resolve_grouping,
    resolve_rating_grouping,
    serialize_plan_json,
)
from tests.plan.helpers import (
    base_plan,
    base_players,
    explicit_two_divisions,
    make_player,
    rating_players,
)


@pytest.mark.parametrize(
    ("player_count", "group_size", "merge_remainder", "expected_sizes"),
    [
        (20, 8, True, [8, 12]),
        (17, 8, True, [8, 9]),
        (12, 8, True, [12]),
        (24, 8, True, [8, 8, 8]),
        (20, 8, False, [8, 8, 4]),
        (17, 8, False, [8, 8, 1]),
        (16, 8, True, [8, 8]),
        (9, 8, True, [9]),
        (1, 8, True, [1]),
        (3, 2, True, [3]),
    ],
)
def test_rating_grouping_remainder_cases(
    player_count: int,
    group_size: int,
    merge_remainder: bool,
    expected_sizes: list[int],
) -> None:
    grouping = resolve_rating_grouping(
        rating_players(player_count),
        RatingGroupingConfig(
            group_size=group_size,
            merge_remainder=merge_remainder,
            name_prefix="Division",
        ),
    )

    assert [len(division.players) for division in grouping.divisions] == expected_sizes
    assert [division.order for division in grouping.divisions] == list(
        range(1, len(expected_sizes) + 1)
    )
    assert [division.key for division in grouping.divisions] == [
        f"division-{index}" for index in range(1, len(expected_sizes) + 1)
    ]
    assert [division.name for division in grouping.divisions] == [
        f"Division {index}" for index in range(1, len(expected_sizes) + 1)
    ]


def test_rating_grouping_omitted_or_large_group_size_forms_one_group() -> None:
    players = rating_players(5)

    omitted = resolve_rating_grouping(players, RatingGroupingConfig())
    large = resolve_rating_grouping(players, RatingGroupingConfig(group_size=8))
    exact = resolve_rating_grouping(players, RatingGroupingConfig(group_size=5))

    for grouping in (omitted, large, exact):
        assert len(grouping.divisions) == 1
        assert grouping.divisions[0].key == "division-1"
        assert grouping.divisions[0].name == "Division 1"
        assert [player.display_number for player in grouping.divisions[0].players] == [
            1,
            2,
            3,
            4,
            5,
        ]


def test_rating_grouping_display_numbers_order_prefix_and_mappings() -> None:
    grouping = resolve_rating_grouping(
        rating_players(20),
        RatingGroupingConfig(group_size=8, name_prefix="Group"),
    )

    assert [division.players[0].key for division in grouping.divisions] == ["p01", "p09"]
    assert [player.display_number for player in grouping.divisions[0].players] == list(range(1, 9))
    assert [player.display_number for player in grouping.divisions[1].players] == list(range(1, 13))
    assert [division.name for division in grouping.divisions] == ["Group 1", "Group 2"]
    assert set(grouping.divisions_by_key) == {"division-1", "division-2"}
    assert grouping.players_by_key["p01"].details.rating == 1999
    assert grouping.players_by_key["p20"].display_number == 12
    assert grouping.division_key_by_player["p01"] == "division-1"
    assert grouping.division_key_by_player["p09"] == "division-2"
    assert grouping.division_key_by_player["p20"] == "division-2"


def test_rating_grouping_ties_names_missing_ratings_and_input_order_independence() -> None:
    players = (
        make_player("z", "Zed", rating=1800),
        make_player("a", "Alpha", rating=1800),
        make_player("b", "Beta", rating=1700),
        make_player("m", "Missing B", rating=None),
        make_player("n", "Missing A", rating=None),
    )
    grouping = resolve_rating_grouping(
        players,
        RatingGroupingConfig(group_size=10),
    )
    reversed_grouping = resolve_rating_grouping(
        tuple(reversed(players)),
        RatingGroupingConfig(group_size=10),
    )

    assert grouping == reversed_grouping
    assert [player.key for player in grouping.divisions[0].players] == [
        "a",
        "z",
        "b",
        "n",
        "m",
    ]


def test_rating_grouping_tie_breaks_same_name_by_key_in_plan() -> None:
    players = (
        PlanPlayer("p2", PlayerDetails("Same Name", rating=1500)),
        PlanPlayer("p1", PlayerDetails("same name", rating=1500)),
    )
    plan = base_plan(
        players=players,
        planned_rounds=1,
        grouping=RatingGroupingConfig(group_size=2),
    )
    reversed_plan = base_plan(
        players=tuple(reversed(players)),
        planned_rounds=1,
        grouping=RatingGroupingConfig(group_size=2),
    )

    assert plan == reversed_plan
    grouping = resolve_grouping(plan)
    assert grouping == resolve_grouping(reversed_plan)
    assert [player.key for player in grouping.divisions[0].players] == ["p1", "p2"]
    assert parse_plan_toml(emit_plan_toml(plan)) == plan
    assert parse_plan_json(serialize_plan_json(plan)) == plan


def test_rating_grouping_empty_players_is_an_error() -> None:
    with pytest.raises(PlanValidationError) as exc_info:
        resolve_rating_grouping((), RatingGroupingConfig(group_size=8))

    assert exc_info.value.path == "players"
    assert "at least one player" in exc_info.value.message


@pytest.mark.parametrize("bad_size", [0, -1, True, "8"])
def test_rating_grouping_config_rejects_invalid_group_size(bad_size: object) -> None:
    with pytest.raises(PlanValidationError):
        RatingGroupingConfig(group_size=bad_size)  # type: ignore[arg-type]


def test_explicit_grouping_preserves_declaration_order_and_display_numbers() -> None:
    plan = base_plan()
    grouping = resolve_grouping(plan)

    assert grouping == resolve_grouping(plan)
    assert [division.key for division in grouping.divisions] == ["open", "intermediate"]
    assert [division.name for division in grouping.divisions] == ["Open", "Intermediate"]
    assert [division.order for division in grouping.divisions] == [1, 2]
    assert [player.key for player in grouping.divisions[0].players] == [
        "alice",
        "bob",
        "cara",
    ]
    assert [player.display_number for player in grouping.divisions[0].players] == [1, 2, 3]
    assert [player.key for player in grouping.divisions[1].players] == ["dan", "eve"]
    assert [player.display_number for player in grouping.divisions[1].players] == [1, 2]
    assert grouping.division_key_by_player["cara"] == "open"
    assert grouping.division_key_by_player["eve"] == "intermediate"
    assert grouping.players_by_key["alice"].details.name == "Alice"
    assert set(grouping.divisions_by_key) == {"open", "intermediate"}


def test_explicit_grouping_unknown_duplicate_and_unassigned_errors() -> None:
    players = rating_players(3)

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_explicit_grouping(
            players,
            ExplicitGroupingConfig(
                divisions=(ExplicitDivisionConfig("a", "A", ("p01", "p02", "p02")),)
            ),
        )
    assert exc_info.value.path == "grouping.divisions[0].players[2]"
    assert "already assigned" in exc_info.value.message

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_explicit_grouping(
            players,
            ExplicitGroupingConfig(
                divisions=(
                    ExplicitDivisionConfig("a", "A", ("p01", "p02")),
                    ExplicitDivisionConfig("b", "B", ("p02", "p03")),
                )
            ),
        )
    assert exc_info.value.path == "grouping.divisions[1].players[0]"
    assert "already assigned" in exc_info.value.message

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_explicit_grouping(
            players,
            ExplicitGroupingConfig(divisions=(ExplicitDivisionConfig("a", "A", ("p01", "zed")),)),
        )
    assert exc_info.value.path == "grouping.divisions[0].players[1]"
    assert "unknown player key" in exc_info.value.message

    with pytest.raises(PlanValidationError) as exc_info:
        resolve_explicit_grouping(
            players,
            ExplicitGroupingConfig(divisions=(ExplicitDivisionConfig("a", "A", ("p01", "p02")),)),
        )
    assert exc_info.value.path == "grouping.divisions"
    assert "unassigned" in exc_info.value.message
    assert "'p03'" in exc_info.value.message


def test_explicit_grouping_config_rejects_empty_and_duplicate_divisions() -> None:
    with pytest.raises(PlanValidationError) as exc_info:
        ExplicitGroupingConfig(divisions=())
    assert exc_info.value.path == "grouping.divisions"

    with pytest.raises(PlanValidationError) as exc_info:
        ExplicitDivisionConfig("a", "A", ())
    assert exc_info.value.path == "grouping.divisions.players"

    with pytest.raises(PlanValidationError) as exc_info:
        ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("a", "A", ("p1",)),
                ExplicitDivisionConfig("a", "B", ("p2",)),
            )
        )
    assert exc_info.value.path == "grouping.divisions[1].key"

    with pytest.raises(PlanValidationError) as exc_info:
        ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("a", "Open", ("p1",)),
                ExplicitDivisionConfig("b", "open", ("p2",)),
            )
        )
    assert exc_info.value.path == "grouping.divisions[1].name"


def test_explicit_grouping_is_independent_of_plan_player_input_order() -> None:
    players = tuple(reversed(rating_players(4)))
    config = ExplicitGroupingConfig(
        divisions=(
            ExplicitDivisionConfig("upper", "Upper", ("p04", "p01")),
            ExplicitDivisionConfig("lower", "Lower", ("p02", "p03")),
        )
    )
    first = resolve_explicit_grouping(players, config)
    second = resolve_explicit_grouping(tuple(reversed(players)), config)

    assert first == second
    assert [player.key for player in first.divisions[0].players] == ["p04", "p01"]
    assert [player.display_number for player in first.divisions[0].players] == [1, 2]


def test_resolve_grouping_dispatches_rating_mode_from_plan() -> None:
    plan = base_plan(
        players=rating_players(4),
        grouping=RatingGroupingConfig(group_size=2),
    )
    grouping = resolve_grouping(plan)

    assert [len(division.players) for division in grouping.divisions] == [2, 2]
    assert [player.display_number for player in grouping.divisions[1].players] == [1, 2]


def test_two_division_explicit_helper_is_valid() -> None:
    grouping = resolve_explicit_grouping(base_players(), explicit_two_divisions())
    assert [division.key for division in grouping.divisions] == ["open", "intermediate"]
