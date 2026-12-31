import json
from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

import pytest

from dornkirk.application import (
    OPERATION_REGISTRY,
    PairingOptions,
    ReconfigureTournamentInput,
    UnknownOperationError,
    input_schema,
    operation_schema,
    result_schema,
    schema_for_type,
)
from dornkirk.application.schemas import _resolved_hints
from dornkirk.domain import (
    Board,
    DivisionId,
    PairingProvenance,
    PlayerId,
    PlayerStatus,
    StandaloneOutcomeKind,
    TournamentId,
)
from dornkirk.domain import RulesetRef as DomainRulesetRef
from dornkirk.pairing import Diagnostic, DiagnosticCode
from dornkirk.pairing import RulesetRef as PairingRulesetRef


def _obj(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value


def _arr(value: object) -> list[Any]:
    assert isinstance(value, list)
    return value


def _json_round_trip(value: object) -> object:
    return json.loads(json.dumps(value, sort_keys=True, allow_nan=False))


def test_every_registry_entry_has_deterministic_json_schemas() -> None:
    for entry in OPERATION_REGISTRY:
        input_first = input_schema(entry)
        input_second = input_schema(entry.name)
        assert input_first == input_second
        assert input_first["type"] == "object"
        assert input_first["title"] == entry.input_type.__name__
        assert isinstance(input_first["properties"], dict)
        assert isinstance(input_first["required"], list)
        assert isinstance(input_first["additionalProperties"], bool)

        result_first = result_schema(entry)
        result_second = result_schema(entry.name)
        assert result_first == result_second

        assert _json_round_trip(input_first) == input_first
        assert _json_round_trip(result_first) == result_first

        manifest = operation_schema(entry)
        assert manifest["name"] == entry.name
        assert manifest["kind"] == entry.kind.value
        assert manifest["confirmation_policy"] == entry.confirmation_policy.value
        assert manifest["input_schema"] == input_first
        assert manifest["result_schema"] == result_first
        assert manifest == operation_schema(entry.name)
        assert _json_round_trip(manifest) == manifest


def test_nested_dataclass_optional_union_enum_and_diagnostic_schemas() -> None:
    tournament_schema = result_schema("get_tournament")
    tournament_properties = _obj(tournament_schema["properties"])
    divisions = _obj(tournament_properties["divisions"])
    assert divisions["type"] == "array"
    division_item = _obj(divisions["items"])
    assert division_item["title"] == "Division"
    division_properties = _obj(division_item["properties"])
    assert division_item["required"] == ["id", "name"]

    player_item = _obj(_obj(division_properties["players"])["items"])
    assert player_item["title"] == "Player"
    player_properties = _obj(player_item["properties"])
    status = _obj(player_properties["status"])
    assert status["enum"] == ["active", "withdrawn"]
    assert status["title"] == "PlayerStatus"
    details = _obj(player_properties["details"])
    assert details["title"] == "PlayerDetails"
    assert details["required"] == ["name"]
    assert set(_obj(details["properties"])) == {
        "name",
        "wespa_id",
        "rating",
        "country",
        "wespa_validation",
    }

    reconfigure = input_schema("reconfigure_tournament")
    assert reconfigure["title"] == ReconfigureTournamentInput.__name__
    assert reconfigure["required"] == []
    reconfigure_properties = _obj(reconfigure["properties"])
    ruleset_optional = _obj(reconfigure_properties["ruleset"])
    ruleset_branches = [_obj(branch) for branch in _arr(ruleset_optional["anyOf"])]
    assert any(branch.get("type") == "null" for branch in ruleset_branches)
    ruleset_object = next(branch for branch in ruleset_branches if branch.get("type") == "object")
    assert ruleset_object["title"] == "RulesetRef"
    assert ruleset_object["required"] == ["identifier", "version"]

    audit_entry = _obj(result_schema("audit_history")["items"])
    assert audit_entry["title"] == "AuditEntry"
    audit_properties = _obj(audit_entry["properties"])
    assert audit_properties["timestamp"] == {
        "type": "string",
        "format": "date-time",
    }
    assert "details" not in _arr(audit_entry["required"])
    details_schema = _obj(audit_properties["details"])
    assert details_schema["type"] == "array"
    pair_schema = _obj(details_schema["items"])
    assert pair_schema["type"] == "array"
    assert pair_schema["minItems"] == 2
    assert pair_schema["maxItems"] == 2
    pair_items = [_arr(pair_schema["prefixItems"])[0], _arr(pair_schema["prefixItems"])[1]]
    assert pair_items[0] == {"type": "string"}
    audit_value = _obj(pair_items[1])
    value_branches = [_obj(branch) for branch in _arr(audit_value["anyOf"])]
    value_types = {branch.get("type") for branch in value_branches}
    assert {"string", "integer", "number", "boolean", "array", "null"} <= value_types

    diagnostic = schema_for_type(Diagnostic)
    assert diagnostic["title"] == "Diagnostic"
    assert diagnostic["required"] == ["code", "message"]
    diagnostic_properties = _obj(diagnostic["properties"])
    code_schema = _obj(diagnostic_properties["code"])
    assert code_schema["type"] == "string"
    assert code_schema["enum"] == [code.value for code in DiagnosticCode]
    context_schema = _obj(diagnostic_properties["context"])
    assert context_schema["type"] == "object"
    assert "anyOf" in _obj(context_schema["additionalProperties"])


def test_pairing_options_union_and_manual_boards_schema() -> None:
    union_schema = schema_for_type(PairingOptions)
    union_branches = [_obj(branch) for branch in _arr(union_schema["anyOf"])]
    option_titles = [branch["title"] for branch in union_branches]
    assert option_titles == [
        "ManualOptions",
        "SeededRandomOptions",
        "RoundRobinOptions",
        "KingOfTheHillOptions",
        "QueenOfTheHillOptions",
        "SwissOptions",
        "QuartileOptions",
    ]

    manual_options = union_branches[0]
    manual_properties = _obj(manual_options["properties"])
    manual_board = _obj(_obj(manual_properties["boards"])["items"])
    assert manual_board["title"] == "ManualBoard"
    players = _obj(_obj(manual_board["properties"])["players"])
    assert players["type"] == "array"
    assert players["minItems"] == 2
    assert players["maxItems"] == 2
    prefix_items = [_obj(item) for item in _arr(players["prefixItems"])]
    assert [item["title"] for item in prefix_items] == ["PlayerId", "PlayerId"]
    assert prefix_items[0]["format"] == "uuid"

    pair_round_input = input_schema("pair_round")
    pair_properties = _obj(pair_round_input["properties"])
    options = _obj(pair_properties["options"])
    assert len(_arr(options["anyOf"])) == 7
    as_of_round_schema = _obj(pair_properties["as_of_round"])
    assert as_of_round_schema["anyOf"] == [
        {"type": "integer"},
        {"type": "null"},
    ]
    assert pair_round_input["required"] == [
        "division_id",
        "round_number",
        "strategy",
        "options",
    ]


def test_ids_enums_tuples_mappings_and_forward_references() -> None:
    assert schema_for_type(UUID) == {"type": "string", "format": "uuid"}
    assert schema_for_type(TournamentId) == {
        "type": "string",
        "format": "uuid",
        "title": "TournamentId",
    }
    assert schema_for_type(DivisionId)["title"] == "DivisionId"
    assert schema_for_type(PlayerId)["title"] == "PlayerId"
    assert schema_for_type(PlayerStatus)["enum"] == ["active", "withdrawn"]
    assert schema_for_type(StandaloneOutcomeKind)["enum"] == ["bye", "forfeit"]
    board_schema = schema_for_type(Board)
    board_properties = _obj(board_schema["properties"])
    assert _obj(board_properties["players"])["minItems"] == 2
    outcome_branches = [_obj(branch) for branch in _arr(_obj(board_properties["outcome"])["anyOf"])]
    assert [branch.get("title") for branch in outcome_branches] == [
        "GameOutcome",
        "ByeForfeitOutcome",
        None,
    ]
    assert outcome_branches[2]["type"] == "null"
    assert outcome_branches[0]["title"] == "GameOutcome"

    mapping_schema = schema_for_type(Mapping[str, int])
    assert mapping_schema == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }
    assert schema_for_type(tuple[str, int]) == {
        "type": "array",
        "prefixItems": [{"type": "string"}, {"type": "integer"}],
        "minItems": 2,
        "maxItems": 2,
    }
    assert schema_for_type(list[int]) == {
        "type": "array",
        "items": {"type": "integer"},
    }
    assert schema_for_type(int | None) == {"anyOf": [{"type": "integer"}, {"type": "null"}]}

    rounds = result_schema("get_division_rounds")
    assert rounds["type"] == "array"
    round_schema = _obj(rounds["items"])
    assert round_schema["title"] == "Round"
    round_properties = _obj(round_schema["properties"])
    provenance = _obj(round_properties["pairing_provenance"])
    provenance_branches = [_obj(branch) for branch in _arr(provenance["anyOf"])]
    assert any(branch.get("title") == "PairingProvenance" for branch in provenance_branches)
    provenance_object = next(
        branch for branch in provenance_branches if branch.get("title") == "PairingProvenance"
    )
    ruleset = _obj(_obj(provenance_object["properties"])["ruleset"])
    assert ruleset["title"] == "RulesetRef"
    assert ruleset["required"] == ["identifier", "version"]


def test_recursive_plan_option_schema_uses_defs_and_is_json_serializable() -> None:
    prepare_manifest = operation_schema("prepare_tournament")
    assert _json_round_trip(prepare_manifest) == prepare_manifest
    prepare_input = _obj(prepare_manifest["input_schema"])
    assert "$defs" in prepare_input
    prepare_defs = _obj(prepare_input["$defs"])
    assert "PlanOptionValue" in prepare_defs
    assert "anyOf" in _obj(prepare_defs["PlanOptionValue"])

    query_manifest = operation_schema("get_tournament_plan")
    assert _json_round_trip(query_manifest) == query_manifest
    plan_schema = result_schema("get_tournament_plan")
    assert "$defs" in plan_schema
    assert "PlanOptionValue" in _obj(plan_schema["$defs"])
    view_properties = _obj(plan_schema["properties"])
    query_divs = _obj(view_properties["divisions"])
    assert query_divs["type"] == "array"
    assert _obj(query_divs["items"])["title"] == "EffectivePlanDivision"
    serialized = json.dumps(query_manifest, sort_keys=True, allow_nan=False)
    assert json.loads(serialized) == query_manifest


def test_schema_generation_rejects_unsupported_types() -> None:
    with pytest.raises(TypeError, match="Unsupported schema annotation"):
        schema_for_type(42)
    with pytest.raises(TypeError, match="Only string-keyed mappings"):
        schema_for_type(dict[int, str])
    with pytest.raises(UnknownOperationError):
        input_schema("not_an_operation")


def test_forward_reference_hints_prefer_the_owning_package() -> None:
    resolved = _resolved_hints(PairingProvenance)
    resolved_ruleset = resolved["ruleset"]
    assert resolved_ruleset is DomainRulesetRef
    assert resolved_ruleset is not cast(object, PairingRulesetRef)
    assert DomainRulesetRef.__module__ == "dornkirk.domain.tournament"

    provenance_schema = schema_for_type(PairingProvenance)
    ruleset = _obj(_obj(provenance_schema["properties"])["ruleset"])
    assert ruleset["title"] == "RulesetRef"
    assert ruleset["required"] == ["identifier", "version"]
