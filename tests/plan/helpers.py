"""Shared builders for pure tournament-plan tests."""

from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    GroupingConfig,
    PlanPlayer,
    PlayerDetails,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    RulesetRef,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
)


def make_player(
    key: str,
    name: str | None = None,
    *,
    rating: int | None = None,
    wespa_id: str | None = None,
    country: str | None = None,
) -> PlanPlayer:
    return PlanPlayer(
        key=key,
        details=PlayerDetails(
            name=name if name is not None else key.title(),
            wespa_id=wespa_id,
            rating=rating,
            country=country,
        ),
    )


def rating_players(count: int) -> tuple[PlanPlayer, ...]:
    return tuple(
        make_player(
            f"p{index:02d}",
            f"Player {index:02d}",
            rating=2000 - index,
            wespa_id=f"W{index:02d}",
            country="USA",
        )
        for index in range(1, count + 1)
    )


def explicit_two_divisions() -> ExplicitGroupingConfig:
    return ExplicitGroupingConfig(
        divisions=(
            ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
            ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
        )
    )


def base_players() -> tuple[PlanPlayer, ...]:
    return (
        make_player("alice", "Alice", rating=1800, wespa_id="W1", country="USA"),
        make_player("bob", "Bob", rating=1700, wespa_id="W2", country="GBR"),
        make_player("cara", "Cara", rating=1600, wespa_id="W3", country="NZL"),
        make_player("dan", "Dan", rating=1500, wespa_id="W4", country="AUS"),
        make_player("eve", "Eve", rating=1400, wespa_id="W5", country="CAN"),
    )


def base_plan(
    *,
    players: tuple[PlanPlayer, ...] | None = None,
    planned_rounds: int = 2,
    grouping: GroupingConfig | None = None,
    schedule: ScheduleConfig | None = None,
) -> TournamentPlan:
    roster = players if players is not None else base_players()
    grouping_config = grouping if grouping is not None else explicit_two_divisions()
    schedule_config = (
        schedule
        if schedule is not None
        else ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, planned_rounds),)),
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        )
    )
    return TournamentPlan(
        name="Spring Open",
        planned_rounds=planned_rounds,
        ruleset=RulesetRef("wespa", "0.1"),
        players=roster,
        grouping=grouping_config,
        schedule=schedule_config,
    )
