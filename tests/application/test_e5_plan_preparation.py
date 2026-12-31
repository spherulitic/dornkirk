"""E5 plan preparation, canonical option conversion, effective plans, and export."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentPlanDerivationError,
    TournamentPlanExportError,
    TournamentService,
    derive_tournament_plan_view,
    options_from_canonical_json,
    options_to_canonical_json,
)
from dornkirk.domain import (
    DivisionId,
    DivisionPairingSchedule,
    PlayerId,
    RoundPairingPolicy,
    TournamentId,
)
from dornkirk.tournament_plan import (
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    KingOfTheHillOptions,
    QuartileOptions,
    QueenOfTheHillOptions,
    SwissOptions,
    parse_plan_toml,
    plan_digest,
    serialize_plan_json,
)

NOW = datetime(2026, 8, 1, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


E5_PLAN_TOML = """plan_version = 1

[tournament]
name = "E5 Preparation Cup"
planned_rounds = 4
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "a1"
name = "Alice"
rating = 1900

[[players]]
key = "a2"
name = "Bob"
rating = 1800

[[players]]
key = "b1"
name = "Cara"
rating = 1700

[[players]]
key = "b2"
name = "Dan"
rating = 1600

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["a1", "a2"]

[[grouping.divisions]]
key = "inter"
name = "Intermediate"
players = ["b1", "b2"]

[[schedule]]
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
division = "inter"
rounds = "1"
strategy = "king_of_the_hill"
strategy_version = "1"
as_of_round = 0

[[schedule]]
division = "inter"
rounds = "2"
strategy = "queen_of_the_hill"
strategy_version = "1"
as_of_round = 1
options = { seed = 5 }

[[schedule]]
division = "inter"
rounds = "3-4"
strategy = "swiss"
strategy_version = "1"
options = { allowed_repeats = 2 }
"""


def _service() -> TournamentService:
    return TournamentService(
        InMemoryTournamentRepository(),
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def test_prepare_new_strategies_as_of_and_quartile_effective_export() -> None:
    plan = parse_plan_toml(E5_PLAN_TOML)
    service = _service()
    tournament = service.prepare_tournament(plan, context=HUMAN)
    assert tournament.prepared_plan is not None
    assert tournament.prepared_plan.canonical_json == serialize_plan_json(plan)
    assert tournament.prepared_plan.digest == plan_digest(plan)

    schedules = {
        schedule.division_id: {policy.round_number: policy for policy in schedule.rounds}
        for schedule in tournament.pairing_schedule
    }
    open_id = tournament.divisions[0].id
    inter_id = tournament.divisions[1].id
    for round_number in (1, 2, 3):
        policy = schedules[open_id][round_number]
        assert policy.strategy_identifier == "quartile"
        assert policy.strategy_version == "1"
        assert policy.options_json == '{"block_start_round":1,"seed":9}'
        assert policy.as_of_round == 0
    open_four = schedules[open_id][4]
    assert open_four.strategy_identifier == "swiss"
    assert open_four.options_json == '{"allowed_repeats":1,"seed":17}'
    assert open_four.as_of_round == 2

    inter_one = schedules[inter_id][1]
    assert inter_one.strategy_identifier == "king_of_the_hill"
    assert inter_one.options_json == "{}"
    assert inter_one.as_of_round == 0
    inter_two = schedules[inter_id][2]
    assert inter_two.strategy_identifier == "queen_of_the_hill"
    assert inter_two.options_json == '{"seed":5}'
    assert inter_two.as_of_round == 1
    for round_number in (3, 4):
        inter_policy = schedules[inter_id][round_number]
        assert inter_policy.strategy_identifier == "swiss"
        assert inter_policy.options_json == '{"allowed_repeats":2}'
        assert inter_policy.as_of_round is None

    view = service.get_tournament_plan()
    assert view.schedule_complete
    assert view.effective_plan is not None
    effective = view.effective_plan
    entries = {
        (entry.division_key, entry.rounds.resolve(4)[0]): entry
        for entry in effective.schedule.entries
    }
    assert entries[("open", 1)].as_of_round == 0
    assert entries[("open", 1)].options == QuartileOptions(block_start_round=1, seed=9)
    assert entries[("open", 4)].as_of_round == 2
    assert entries[("open", 4)].options == SwissOptions(allowed_repeats=1, seed=17)
    assert entries[("inter", 1)].as_of_round == 0
    assert entries[("inter", 1)].options == KingOfTheHillOptions()
    assert entries[("inter", 2)].as_of_round == 1
    assert entries[("inter", 3)].as_of_round is None
    assert entries[("inter", 3)].options == SwissOptions(allowed_repeats=2)
    assert isinstance(effective.grouping, ExplicitGroupingConfig)

    exported = view.export_toml()
    parsed = parse_plan_toml(exported)
    assert parsed == effective
    assert parse_plan_toml(view.export_toml()) == parsed


def test_canonical_option_json_roundtrip_and_validation_for_new_strategies() -> None:
    cases = (
        ("king_of_the_hill", "1", KingOfTheHillOptions(), "{}"),
        ("king_of_the_hill", "1", KingOfTheHillOptions(seed=-4), '{"seed":-4}'),
        ("queen_of_the_hill", "1", QueenOfTheHillOptions(seed=12), '{"seed":12}'),
        ("swiss", "1", SwissOptions(), '{"allowed_repeats":0}'),
        (
            "swiss",
            "1",
            SwissOptions(allowed_repeats=2, seed=7),
            '{"allowed_repeats":2,"seed":7}',
        ),
        ("quartile", "1", QuartileOptions(), "{}"),
        (
            "quartile",
            "1",
            QuartileOptions(block_start_round=4, seed=3),
            '{"block_start_round":4,"seed":3}',
        ),
    )
    for identifier, version, options, expected_json in cases:
        assert options_to_canonical_json(options) == expected_json
        assert options_from_canonical_json(identifier, version, expected_json) == options

    future_json = '{"a":[1,2],"nested":{"x":"y"}}'
    assert options_from_canonical_json("future_strategy", "9", future_json) == (
        FutureStrategyOptions({"a": (1, 2), "nested": {"x": "y"}})
    )

    invalid: tuple[tuple[str, str, str, str], ...] = (
        ("king_of_the_hill", "2", "{}", "unsupported version"),
        ("queen_of_the_hill", "1", '{"extra":1}', "unknown queen_of_the_hill"),
        ("king_of_the_hill", "1", '{"seed":true}', "seed must be"),
        ("swiss", "2", "{}", "unsupported version"),
        ("swiss", "1", '{"allowed_repeats":-1}', "allowed_repeats"),
        ("swiss", "1", '{"allowed_repeats":true}', "allowed_repeats"),
        ("swiss", "1", '{"allowed_repeats":null}', "allowed_repeats"),
        ("swiss", "1", '{"seed":"x"}', "seed must be"),
        ("swiss", "1", '{"extra":1}', "unknown swiss"),
        ("quartile", "2", "{}", "unsupported version"),
        ("quartile", "1", '{"block_start_round":0}', "block_start_round"),
        ("quartile", "1", '{"block_start_round":true}', "block_start_round"),
        ("quartile", "1", '{"extra":1}', "unknown quartile"),
    )
    for identifier, version, raw, fragment in invalid:
        with pytest.raises(TournamentPlanDerivationError) as exc_info:
            options_from_canonical_json(identifier, version, raw)
        assert fragment in exc_info.value.message

    # A null block_start_round is valid and means a fresh block.
    assert (
        options_from_canonical_json("quartile", "1", '{"block_start_round":null}')
        == QuartileOptions()
    )


def test_effective_plan_export_rejects_corrupted_as_of_or_options() -> None:
    plan = parse_plan_toml(E5_PLAN_TOML)
    service = _service()
    tournament = service.prepare_tournament(plan, context=HUMAN)
    open_id = tournament.divisions[0].id
    updated_schedules = tuple(
        DivisionPairingSchedule(
            schedule.division_id,
            tuple(
                RoundPairingPolicy(
                    policy.round_number,
                    policy.strategy_identifier,
                    policy.strategy_version,
                    policy.options_json,
                    as_of_round=(
                        99
                        if schedule.division_id == open_id and policy.round_number == 4
                        else policy.as_of_round
                    ),
                )
                for policy in schedule.rounds
            ),
        )
        if schedule.division_id == open_id
        else schedule
        for schedule in tournament.pairing_schedule
    )
    corrupted = replace(tournament, pairing_schedule=updated_schedules)
    view = derive_tournament_plan_view(corrupted)
    with pytest.raises(TournamentPlanExportError, match="not valid"):
        view.export_toml()
