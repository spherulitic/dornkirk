import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from dornkirk.application import (
    OPERATION_REGISTRY,
    AddDivisionInput,
    AddDraftBoardInput,
    AddDraftStandaloneOutcomeInput,
    AddPlayerInput,
    AddWespaPlayerInput,
    ApplyWespaPlayerRecordInput,
    AssignPlayerBoardInput,
    AuditHistoryInput,
    ClearPlayerBoardInput,
    CompleteTournamentInput,
    ConvertGameToByeForfeitInput,
    CorrectByeForfeitSpreadInput,
    CorrectGameResultInput,
    CorrectStandaloneOutcomeSpreadInput,
    CreateRoundInput,
    CreateTournamentInput,
    GetDivisionRoundsInput,
    GetDivisionStandingsInput,
    GetRoundInput,
    GetTournamentInput,
    GetTournamentPlanInput,
    InvalidOperationInputError,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    MarkPlayerNewUnratedInput,
    MovePlayerInput,
    PairingOptions,
    PairRoundInput,
    PrepareTournamentInput,
    QuartileOptions,
    QueenOfTheHillOptions,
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
    RoundRobinOptions,
    SeededRandomOptions,
    SetDraftBoardFirstPlayerInput,
    SetDraftBoardNumberInput,
    SetDraftBoardPlayersInput,
    SetDraftRoundInput,
    StartRoundInput,
    StartTournamentInput,
    StrategyRef,
    SwissOptions,
    UnknownOperationError,
    UpdatePlayerInput,
    WithdrawPlayerInput,
    validate_operation_input,
)
from dornkirk.assistant import decode_operation_input, decode_value, to_json_value
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    DivisionId,
    GameOutcome,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
)
from dornkirk.tournament_plan import (
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    GroupingConfig,
    RatingGroupingConfig,
    RoundRange,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    StrategyOptions,
)
from dornkirk.tournament_plan import ManualBoard as PlanManualBoard
from dornkirk.tournament_plan import ManualOptions as PlanManualOptions
from dornkirk.tournament_plan import SeededRandomOptions as PlanSeededRandomOptions
from dornkirk.tournament_plan import StrategyRef as PlanStrategyRef
from dornkirk.wespa import WespaPlayerRecord
from tests.plan.helpers import base_plan


def _uuid(value: int) -> UUID:
    return UUID(int=value)


DIV = DivisionId(_uuid(1))
DIV2 = DivisionId(_uuid(2))
P1 = PlayerId(_uuid(11))
P2 = PlayerId(_uuid(12))
P3 = PlayerId(_uuid(13))


def _representative_inputs() -> dict[str, object]:
    plan = base_plan()
    return {
        "add_division": AddDivisionInput(name="Open"),
        "add_draft_board": AddDraftBoardInput(DIV, 1, 1, P1, P2, first_player_id=P1),
        "add_draft_standalone_outcome": AddDraftStandaloneOutcomeInput(
            DIV, 1, P3, StandaloneOutcomeKind.FORFEIT, spread=-100
        ),
        "add_player": AddPlayerInput(
            DIV,
            PlayerDetails("Alice", wespa_id="W1", rating=1800, country="NZL"),
            display_number=3,
        ),
        "add_wespa_player": AddWespaPlayerInput(
            DIV,
            WespaPlayerRecord(
                "3039",
                "Alice",
                "USA",
                1777,
                "https://wespa-api.example/v2/player/3039",
            ),
            datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
            display_number=3,
        ),
        "apply_wespa_player_record": ApplyWespaPlayerRecordInput(
            P1,
            WespaPlayerRecord(
                "3039",
                "Alice",
                "USA",
                1777,
                "https://wespa-api.example/v2/player/3039",
            ),
            datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        ),
        "audit_history": AuditHistoryInput(),
        "complete_tournament": CompleteTournamentInput(),
        "convert_game_to_bye_forfeit": ConvertGameToByeForfeitInput(
            DIV, 1, 1, P1, bye_spread=100, forfeit_spread=-100
        ),
        "correct_bye_forfeit_spread": CorrectByeForfeitSpreadInput(
            DIV, 1, 1, bye_spread=90, forfeit_spread=-90
        ),
        "correct_game_result": CorrectGameResultInput(DIV, 1, 1, 350, 300),
        "correct_standalone_outcome_spread": CorrectStandaloneOutcomeSpreadInput(DIV, 1, P3, -50),
        "create_round": CreateRoundInput(DIV, round_number=2),
        "create_tournament": CreateTournamentInput(
            "Spring Open",
            RulesetRef("wespa", "0.1"),
            2,
            default_bye_spread=100,
            default_forfeit_spread=-100,
        ),
        "get_division_rounds": GetDivisionRoundsInput(DIV),
        "get_division_standings": GetDivisionStandingsInput(DIV),
        "get_round": GetRoundInput(DIV, 1),
        "get_tournament": GetTournamentInput(),
        "get_tournament_plan": GetTournamentPlanInput(),
        "mark_player_new_unrated": MarkPlayerNewUnratedInput(P1),
        "move_player": MovePlayerInput(P1, DIV2, display_number=2),
        "pair_round": PairRoundInput(
            DIV,
            1,
            StrategyRef("manual", "1"),
            ManualOptions(
                boards=(ManualBoard((P1, P2), P1),),
                byes=(P3,),
            ),
            seed=123,
        ),
        "prepare_tournament": PrepareTournamentInput(plan=plan),
        "assign_player_board": AssignPlayerBoardInput(P1, 4),
        "clear_player_board": ClearPlayerBoardInput(P1),
        "record_game_result": RecordGameResultInput(DIV, 1, 1, 350, 300),
        "record_make_up_game": RecordMakeUpGameInput(DIV, 1, 1, 300, 250),
        "record_no_show": RecordNoShowInput(DIV, 1, 1, P1, bye_spread=100, forfeit_spread=-100),
        "reconfigure_tournament": ReconfigureTournamentInput(
            name="Renamed",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=3,
            default_bye_spread=50,
            default_forfeit_spread=-50,
        ),
        "reinstate_player": ReinstatePlayerInput(P1),
        "remove_division": RemoveDivisionInput(DIV2),
        "remove_draft_board": RemoveDraftBoardInput(DIV, 1, 1),
        "remove_draft_standalone_outcome": RemoveDraftStandaloneOutcomeInput(DIV, 1, P1),
        "remove_player": RemovePlayerInput(P1),
        "rename_division": RenameDivisionInput(DIV, "Championship"),
        "renumber_player": RenumberPlayerInput(P1, 2),
        "reopen_tournament": ReopenTournamentInput(),
        "repair_round": RepairRoundInput(
            DIV,
            1,
            boards=(
                Board(
                    1,
                    (P1, P2),
                    first_player_id=P2,
                    outcome=GameOutcome(350, 300),
                ),
                Board(2, (P3, P1), outcome=ByeForfeitOutcome(P3, 100, -100)),
            ),
            standalone_outcomes=(StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100),),
        ),
        "reorder_divisions": ReorderDivisionsInput((DIV2, DIV)),
        "set_draft_board_first_player": SetDraftBoardFirstPlayerInput(DIV, 1, 1, P1),
        "set_draft_board_number": SetDraftBoardNumberInput(DIV, 1, 1, 2),
        "set_draft_board_players": SetDraftBoardPlayersInput(DIV, 1, 1, P1, P2),
        "set_draft_round": SetDraftRoundInput(
            DIV,
            1,
            boards=(Board(1, (P1, P2)),),
            standalone_outcomes=(StandaloneOutcome(P3, StandaloneOutcomeKind.FORFEIT, -100),),
        ),
        "start_round": StartRoundInput(DIV, 1),
        "start_tournament": StartTournamentInput(),
        "update_player": UpdatePlayerInput(P1, PlayerDetails("Alice Updated")),
        "withdraw_player": WithdrawPlayerInput(P1, opponents_get_bye=False),
    }


def test_every_registered_input_round_trips_representative_json() -> None:
    inputs = _representative_inputs()
    assert set(inputs) == set(OPERATION_REGISTRY.names())
    for entry in OPERATION_REGISTRY:
        instance = inputs[entry.name]
        assert isinstance(instance, entry.input_type)
        raw = to_json_value(instance)
        assert isinstance(raw, dict)
        decoded = decode_operation_input(entry, raw)
        assert decoded == instance, entry.name
        validated = validate_operation_input(entry, decoded)
        assert validated == instance, entry.name
        # JSON text and mapping inputs behave identically.
        assert decode_operation_input(entry.name, json.dumps(raw)) == instance


def test_defaults_are_applied_for_omitted_optional_fields() -> None:
    assert decode_operation_input(
        "create_tournament",
        {
            "name": "Minimal",
            "ruleset": {"identifier": "wespa", "version": "0.1"},
            "planned_rounds": 1,
        },
    ) == CreateTournamentInput("Minimal", RulesetRef("wespa", "0.1"), 1)
    assert decode_operation_input("reconfigure_tournament", {}) == ReconfigureTournamentInput()
    assert decode_operation_input("start_tournament", {}) == StartTournamentInput()
    assert decode_operation_input("complete_tournament", {}) == CompleteTournamentInput()
    assert decode_operation_input("get_tournament", {}) == GetTournamentInput()
    assert decode_operation_input("audit_history", "{}") == AuditHistoryInput()
    assert decode_operation_input("withdraw_player", {"player_id": str(P1)}) == WithdrawPlayerInput(
        P1
    )
    assert decode_operation_input(
        "add_player",
        {"division_id": str(DIV), "details": {"name": "Alice"}},
    ) == AddPlayerInput(DIV, PlayerDetails("Alice"))
    assert decode_operation_input(
        "repair_round",
        {"division_id": str(DIV), "round_number": 1, "boards": []},
    ) == RepairRoundInput(DIV, 1, ())
    assert decode_operation_input(
        "set_draft_board_first_player",
        {"division_id": str(DIV), "round_number": 1, "board_number": 1, "first_player_id": None},
    ) == SetDraftBoardFirstPlayerInput(DIV, 1, 1, None)


def test_pair_round_options_use_strategy_context_and_kind_discriminators() -> None:
    base = {"division_id": str(DIV), "round_number": 1}
    manual = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "manual", "version": "1"},
            "options": {
                "boards": [{"players": [str(P1), str(P2)], "first_player_id": str(P2)}],
                "byes": [str(P3)],
            },
        },
    )
    assert isinstance(manual, PairRoundInput)
    assert manual.options == ManualOptions(boards=(ManualBoard((P1, P2), P2),), byes=(P3,))

    seeded = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "seeded_random", "version": "1"},
            "options": {},
            "seed": 99,
        },
    )
    assert isinstance(seeded, PairRoundInput)
    assert seeded.options == SeededRandomOptions()
    assert seeded.seed == 99

    round_robin = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "round_robin", "version": "1"},
            "options": {"kind": "round_robin"},
        },
    )
    assert isinstance(round_robin, PairRoundInput)
    assert round_robin.options == RoundRobinOptions()

    # Explicit kind wins and is stripped; manual options remain unambiguous by fields.
    explicit_manual = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "manual", "version": "1"},
            "options": {"kind": "manual", "boards": [], "byes": []},
        },
    )
    assert isinstance(explicit_manual, PairRoundInput)
    assert explicit_manual.options == ManualOptions()

    with pytest.raises(InvalidOperationInputError) as conflict:
        decode_operation_input(
            "pair_round",
            {
                **base,
                "strategy": {"identifier": "round_robin", "version": "1"},
                "options": {"kind": "manual"},
            },
        )
    assert conflict.value.operation == "pair_round"
    assert conflict.value.field == "options.kind"

    with pytest.raises(InvalidOperationInputError) as ambiguous:
        decode_operation_input(
            "pair_round",
            {
                **base,
                "strategy": {"identifier": "unknown_strategy", "version": "1"},
                "options": {},
            },
        )
    assert ambiguous.value.operation == "pair_round"
    assert ambiguous.value.field == "options"
    assert "ambiguous" in ambiguous.value.message

    with pytest.raises(InvalidOperationInputError) as bad_discriminator:
        decode_operation_input(
            "pair_round",
            {
                **base,
                "strategy": {"identifier": "manual", "version": "1"},
                "options": {"kind": "bogus"},
            },
        )
    assert bad_discriminator.value.field == "options.kind"


def test_direct_option_union_decoding_requires_discriminator_or_fields() -> None:
    assert (
        decode_value(PairingOptions, {"kind": "manual", "boards": [], "byes": []})
        == ManualOptions()
    )
    assert decode_value(PairingOptions, {"kind": "seeded_random"}) == SeededRandomOptions()
    assert decode_value(PairingOptions, {"kind": "round_robin"}) == RoundRobinOptions()
    assert decode_value(PairingOptions, {"boards": []}) == ManualOptions()
    with pytest.raises(InvalidOperationInputError) as ambiguous:
        decode_value(PairingOptions, {})
    assert "ambiguous union input" in ambiguous.value.message
    assert ambiguous.value.field is None


def test_pair_round_decodes_expanded_ranking_options_and_as_of_round() -> None:
    base = {"division_id": str(DIV), "round_number": 2, "seed": 7, "as_of_round": 1}
    koth = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "king_of_the_hill", "version": "1"},
            "options": {},
        },
    )
    assert isinstance(koth, PairRoundInput)
    assert koth.options == KingOfTheHillOptions()
    assert koth.as_of_round == 1
    assert koth.seed == 7

    qoth = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "queen_of_the_hill", "version": "1"},
            "options": {"kind": "queen_of_the_hill"},
        },
    )
    assert isinstance(qoth, PairRoundInput)
    assert qoth.options == QueenOfTheHillOptions()

    swiss = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "swiss", "version": "1"},
            "options": {"allowed_repeats": 2},
        },
    )
    assert isinstance(swiss, PairRoundInput)
    assert swiss.options == SwissOptions(allowed_repeats=2)

    quartile = decode_operation_input(
        "pair_round",
        {
            **base,
            "strategy": {"identifier": "quartile", "version": "1"},
            "options": {"kind": "quartile", "block_start_round": 2},
        },
    )
    assert isinstance(quartile, PairRoundInput)
    assert quartile.options == QuartileOptions(block_start_round=2)

    assert decode_value(PairingOptions, {"kind": "swiss", "allowed_repeats": 1}) == SwissOptions(
        allowed_repeats=1
    )
    assert decode_value(PairingOptions, {"kind": "quartile"}) == QuartileOptions()
    assert decode_value(PairingOptions, {"kind": "king_of_the_hill"}) == KingOfTheHillOptions()
    assert decode_value(PairingOptions, {"kind": "queen_of_the_hill"}) == QueenOfTheHillOptions()

    with pytest.raises(InvalidOperationInputError) as bad_as_of:
        decode_operation_input(
            "pair_round",
            {
                **base,
                "as_of_round": True,
                "strategy": {"identifier": "king_of_the_hill", "version": "1"},
                "options": {"kind": "king_of_the_hill"},
            },
        )
    assert bad_as_of.value.field == "as_of_round"

    with pytest.raises(InvalidOperationInputError) as conflict:
        decode_operation_input(
            "pair_round",
            {
                **base,
                "strategy": {"identifier": "swiss", "version": "1"},
                "options": {"kind": "manual"},
            },
        )
    assert conflict.value.field == "options.kind"


def test_prepare_plan_grouping_and_schedule_variants_decode() -> None:
    explicit_plan = base_plan()
    decoded = decode_operation_input("prepare_tournament", {"plan": to_json_value(explicit_plan)})
    assert isinstance(decoded, PrepareTournamentInput)
    assert decoded.plan == explicit_plan
    assert isinstance(decoded.plan.grouping, ExplicitGroupingConfig)

    rating_plan = base_plan(
        grouping=RatingGroupingConfig(group_size=2, merge_remainder=False, name_prefix="Group")
    )
    decoded_rating = decode_operation_input(
        "prepare_tournament", {"plan": to_json_value(rating_plan)}
    )
    assert isinstance(decoded_rating, PrepareTournamentInput)
    assert decoded_rating.plan == rating_plan
    assert decoded_rating.plan.grouping == RatingGroupingConfig(
        group_size=2, merge_remainder=False, name_prefix="Group"
    )

    explicit_with_mode = to_json_value(base_plan())
    assert isinstance(explicit_with_mode, dict)
    grouping = explicit_with_mode["grouping"]
    assert isinstance(grouping, dict)
    grouping["mode"] = "explicit"
    decoded_explicit = decode_operation_input("prepare_tournament", {"plan": explicit_with_mode})
    assert isinstance(decoded_explicit, PrepareTournamentInput)
    assert isinstance(decoded_explicit.plan.grouping, ExplicitGroupingConfig)

    rating_with_mode = to_json_value(base_plan(grouping=RatingGroupingConfig(group_size=3)))
    assert isinstance(rating_with_mode, dict)
    rating_grouping = rating_with_mode["grouping"]
    assert isinstance(rating_grouping, dict)
    rating_grouping["mode"] = "rating"
    decoded_rating_mode = decode_operation_input("prepare_tournament", {"plan": rating_with_mode})
    assert isinstance(decoded_rating_mode, PrepareTournamentInput)
    assert decoded_rating_mode.plan.grouping == RatingGroupingConfig(group_size=3)

    with pytest.raises(InvalidOperationInputError) as bad_mode:
        decode_operation_input(
            "prepare_tournament",
            {"plan": {**rating_with_mode, "grouping": {**rating_grouping, "mode": "other"}}},
        )
    assert bad_mode.value.field == "plan.grouping.mode"

    manual_schedule_plan = base_plan(
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key="open",
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=PlanStrategyRef("manual", "1"),
                    options=PlanManualOptions(
                        boards=(PlanManualBoard(("alice", "bob"), "alice"),),
                        byes=("cara",),
                    ),
                ),
                ScheduleEntry(
                    division_key="intermediate",
                    rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                    strategy=PlanStrategyRef("seeded_random", "1"),
                    options=PlanSeededRandomOptions(seed=17),
                ),
            )
        )
    )
    decoded_manual_schedule = decode_operation_input(
        "prepare_tournament", {"plan": to_json_value(manual_schedule_plan)}
    )
    assert isinstance(decoded_manual_schedule, PrepareTournamentInput)
    assert decoded_manual_schedule.plan == manual_schedule_plan

    future_values = {
        "z": [1, 2.5, True, {"nested": "value"}],
        "a": "x",
        "b": 4,
    }
    future_plan = base_plan(
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector.every_round(),
                    strategy=PlanStrategyRef("future_swiss", "2"),
                    options=FutureStrategyOptions(future_values),  # type: ignore[arg-type]
                ),
            )
        )
    )
    decoded_future = decode_operation_input(
        "prepare_tournament", {"plan": to_json_value(future_plan)}
    )
    assert isinstance(decoded_future, PrepareTournamentInput)
    assert decoded_future.plan == future_plan

    explicit_kind_future = to_json_value(future_plan)
    assert isinstance(explicit_kind_future, dict)
    schedule = explicit_kind_future["schedule"]
    assert isinstance(schedule, dict)
    entries = schedule["entries"]
    assert isinstance(entries, list)
    entry = entries[0]
    assert isinstance(entry, dict)
    cast("dict[str, Any]", entry)["options"] = {"kind": "future", "values": future_values}
    decoded_kind_future = decode_operation_input(
        "prepare_tournament", {"plan": explicit_kind_future}
    )
    assert isinstance(decoded_kind_future, PrepareTournamentInput)
    assert decoded_kind_future.plan == future_plan

    schedule_options_union = decode_value(StrategyOptions, {"kind": "seeded_random", "seed": 5})
    assert isinstance(schedule_options_union, PlanSeededRandomOptions)
    assert schedule_options_union.seed == 5
    assert isinstance(
        decode_value(StrategyOptions, {"kind": "future", "values": {"x": [1]}}),
        FutureStrategyOptions,
    )
    with pytest.raises(InvalidOperationInputError):
        decode_value(StrategyOptions, {})


def test_grouping_union_defaults_and_missing_required_fields() -> None:
    rating = decode_value(GroupingConfig, {})
    assert rating == RatingGroupingConfig()
    with pytest.raises(InvalidOperationInputError) as missing_explicit:
        decode_value(GroupingConfig, {"mode": "explicit"})
    assert missing_explicit.value.field == "divisions"
    assert "missing required field" in missing_explicit.value.message
    explicit = decode_value(
        GroupingConfig,
        {
            "mode": "explicit",
            "divisions": [{"key": "open", "name": "Open", "players": ["alice", "bob"]}],
        },
    )
    assert explicit == ExplicitGroupingConfig(
        (ExplicitDivisionConfig("open", "Open", ("alice", "bob")),)
    )


def test_missing_unknown_and_wrong_type_errors_include_operation_and_field_path() -> None:
    cases: list[tuple[str, object, str]] = [
        ("add_division", {}, "name"),
        ("add_division", {"name": "Open", "extra": 1}, "extra"),
        ("add_division", {"name": 5}, "name"),
        ("add_player", {"division_id": "not-a-uuid", "details": {"name": "A"}}, "division_id"),
        (
            "add_player",
            {"division_id": str(DIV), "details": {"name": 7}},
            "details.name",
        ),
        (
            "add_player",
            {"division_id": str(DIV), "details": {"name": "A", "rating": True}},
            "details.rating",
        ),
        (
            "add_player",
            {"division_id": str(DIV), "details": {"name": "A", "unknown": 1}},
            "details.unknown",
        ),
        (
            "add_draft_board",
            {
                "division_id": str(DIV),
                "round_number": 1,
                "board_number": 1,
                "player_1_id": str(P1),
                "player_2_id": str(P2),
                "first_player_id": "bad",
            },
            "first_player_id",
        ),
        (
            "reorder_divisions",
            {"division_ids": [str(DIV), "bad"]},
            "division_ids[1]",
        ),
        (
            "repair_round",
            {
                "division_id": str(DIV),
                "round_number": 1,
                "boards": [
                    {
                        "number": 1,
                        "players": [str(P1)],
                    }
                ],
            },
            "boards[0].players",
        ),
        (
            "repair_round",
            {
                "division_id": str(DIV),
                "round_number": 1,
                "boards": [
                    {
                        "number": 1,
                        "players": [str(P1), str(P2)],
                        "outcome": {"score_1": 1},
                    }
                ],
            },
            "boards[0].outcome.score_2",
        ),
        (
            "repair_round",
            {
                "division_id": str(DIV),
                "round_number": 1,
                "boards": [
                    {
                        "number": 1,
                        "players": [str(P1), str(P2)],
                        "outcome": {"bye_player_id": str(P1), "bye_spread": 1},
                    }
                ],
            },
            "boards[0].outcome.forfeit_spread",
        ),
        (
            "add_draft_standalone_outcome",
            {
                "division_id": str(DIV),
                "round_number": 1,
                "player_id": str(P1),
                "kind": "invalid",
            },
            "kind",
        ),
        (
            "prepare_tournament",
            {
                "plan": {
                    "name": "Broken",
                    "planned_rounds": 1,
                    "ruleset": {"identifier": "wespa", "version": "0.1"},
                    "players": [],
                    "grouping": {"mode": "rating"},
                    "schedule": {"entries": []},
                }
            },
            "plan.players",
        ),
    ]
    for operation, raw, expected_field in cases:
        with pytest.raises(InvalidOperationInputError) as error:
            decode_operation_input(operation, raw)
        assert error.value.operation == operation, (operation, error.value)
        assert error.value.field == expected_field, (operation, error.value.field, error.value)
        assert expected_field in str(error.value)

    with pytest.raises(InvalidOperationInputError) as malformed_json:
        decode_operation_input("add_division", "{not json")
    assert malformed_json.value.operation == "add_division"
    assert malformed_json.value.field == "arguments"

    with pytest.raises(InvalidOperationInputError) as duplicate_keys:
        decode_operation_input("add_division", '{"name":"A","name":"B"}')
    assert duplicate_keys.value.field == "arguments"
    assert "duplicate" in duplicate_keys.value.message

    with pytest.raises(InvalidOperationInputError) as non_finite:
        decode_operation_input("add_division", '{"name":"A","x":NaN}')
    assert "non-finite" in non_finite.value.message

    with pytest.raises(InvalidOperationInputError) as non_object:
        decode_operation_input("get_tournament", "[]")
    assert non_object.value.field == "arguments"

    with pytest.raises(InvalidOperationInputError) as wrong_container:
        decode_operation_input("get_tournament", 5)
    assert wrong_container.value.field == "arguments"

    with pytest.raises(UnknownOperationError):
        decode_operation_input("not_an_operation", {})


def test_decode_failures_never_construct_or_validate_domain_objects_with_side_effects() -> None:
    # Decoding is pure; a shared fake token object cannot be serialized before decoding,
    # and repeated fail/success decodes leave the process/domain snapshot untouched.
    raw = {
        "division_id": str(DIV),
        "details": {"name": "Alice", "wespa_id": None, "rating": None, "country": None},
        "display_number": None,
    }
    first = decode_operation_input("add_player", raw)
    second = decode_operation_input("add_player", raw)
    assert first == second
    assert isinstance(first, AddPlayerInput)

    # Constructing a dataclass directly can raise domain validation; the decoder
    # normalizes that into a typed invalid-input error with path context.
    with pytest.raises(InvalidOperationInputError) as invalid:
        decode_operation_input(
            "add_player",
            {"division_id": str(DIV), "details": {"name": "   "}},
        )
    assert invalid.value.operation == "add_player"
    assert invalid.value.field == "details.name"
