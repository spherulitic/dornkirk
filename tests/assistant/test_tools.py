import dataclasses
from typing import Any, cast

import pytest

from dornkirk.application import (
    OPERATION_REGISTRY,
    GetRoundInput,
    OperationEntry,
    OperationKind,
    OperationRegistry,
    Precondition,
    input_schema,
    schema_for_type,
)
from dornkirk.application.pairing import PairingOptions as ApplicationPairingOptions
from dornkirk.application.registry import ConfirmationPolicy
from dornkirk.assistant import (
    FOCUS_HUD_TOOL,
    LIST_DIVISION_CANDIDATES_TOOL,
    LIST_PLAYER_CANDIDATES_TOOL,
    RESOLVE_DIVISION_TOOL,
    RESOLVE_PLAYER_TOOL,
    ToolCatalog,
    ToolKind,
    default_tool_catalog,
    generate_tools,
    proposal_tool_name,
    query_tool_name,
)
from dornkirk.domain import Tournament
from dornkirk.tournament_plan import GroupingConfig, StrategyOptions

FORBIDDEN_FRAGMENTS = (
    "confirm",
    "execute",
    "sql",
    "shell",
    "filesystem",
    "http",
    "network",
)


def test_catalog_generates_query_and_proposal_tool_per_registry_entry() -> None:
    catalog = default_tool_catalog()
    entries_by_name = {entry.name: entry for entry in OPERATION_REGISTRY}
    assert len(entries_by_name) == 47
    assert len(catalog) == 53
    assert catalog.names() == tuple(sorted(catalog.names()))
    assert catalog == ToolCatalog.from_registry()
    assert catalog == default_tool_catalog()

    query_names = set()
    proposal_names = set()
    for tool in catalog:
        for fragment in FORBIDDEN_FRAGMENTS:
            assert fragment not in tool.name.lower()
        if tool.kind is ToolKind.QUERY:
            query_names.add(tool.name)
            assert tool.operation is not None
            entry = entries_by_name[tool.operation]
            assert entry.kind is OperationKind.QUERY
            assert tool.name == query_tool_name(entry.name)
            assert tool.input_schema == input_schema(entry)
            assert entry.description in tool.description
            assert "no side" in tool.description.lower() or "read-only" in tool.description.lower()
        elif tool.kind is ToolKind.PROPOSAL:
            proposal_names.add(tool.name)
            assert tool.operation is not None
            entry = entries_by_name[tool.operation]
            assert entry.kind is OperationKind.MUTATION
            assert tool.name == proposal_tool_name(entry.name)
            assert tool.input_schema == input_schema(entry)
            assert entry.description in tool.description
            assert "never confirms or executes" in tool.description
            assert entry.confirmation_policy.value in tool.description
        elif tool.kind is ToolKind.REFERENCE:
            assert tool.operation is None
        else:
            assert tool.kind is ToolKind.WORKFLOW
            assert tool.operation is None

    assert query_names == {
        query_tool_name(entry.name)
        for entry in OPERATION_REGISTRY
        if entry.kind is OperationKind.QUERY
    }
    assert proposal_names == {
        proposal_tool_name(entry.name)
        for entry in OPERATION_REGISTRY
        if entry.kind is OperationKind.MUTATION
        and entry.name
        not in {
            "add_player",
            "apply_wespa_player_record",
            "start_tournament",
            "create_round",
            "pair_round",
            "record_game_result",
            "record_no_show",
            "set_draft_round",
            "add_draft_board",
            "remove_draft_board",
            "set_draft_board_players",
            "set_draft_board_number",
            "set_draft_board_first_player",
            "add_draft_standalone_outcome",
            "remove_draft_standalone_outcome",
            "assign_player_board",
            "clear_player_board",
        }
    }
    assert catalog.list_tools(ToolKind.REFERENCE)
    assert {tool.name for tool in catalog.list_tools(ToolKind.REFERENCE)} == {
        RESOLVE_DIVISION_TOOL,
        RESOLVE_PLAYER_TOOL,
        LIST_DIVISION_CANDIDATES_TOOL,
        LIST_PLAYER_CANDIDATES_TOOL,
        FOCUS_HUD_TOOL,
    }
    assert len(catalog.list_tools(ToolKind.QUERY)) == 6
    assert len(catalog.list_tools(ToolKind.PROPOSAL)) == 24
    assert len(catalog.list_tools(ToolKind.WORKFLOW)) == 18


def test_tool_descriptions_schemas_and_order_are_deterministic_and_registry_driven() -> None:
    first = generate_tools()
    second = generate_tools(OPERATION_REGISTRY)
    assert first == second
    assert tuple(tool.name for tool in first) == tuple(sorted(tool.name for tool in first))
    catalog = ToolCatalog(first)
    assert catalog.tools == first
    for tool in first:
        assert catalog.get(tool.name) is tool
        assert tool.name in catalog
        assert tool.description.strip()
        assert tool.input_schema["type"] == "object"


def test_tool_catalog_rejects_duplicates_and_unknown_tools() -> None:
    catalog = default_tool_catalog()
    first = catalog.tools[0]
    with pytest.raises(ValueError, match="duplicate tool name"):
        ToolCatalog((first, first))
    with pytest.raises(Exception) as error:
        catalog.get("query_not_an_operation")
    assert type(error.value).__name__ == "UnknownToolError"
    assert error.value.operation == "query_not_an_operation"  # type: ignore[attr-defined]


def test_registry_additions_and_metadata_changes_are_reflected_by_generated_tools() -> None:
    template_query = OPERATION_REGISTRY.get("get_tournament")
    template_mutation = OPERATION_REGISTRY.get("add_division")
    extra_query = OperationEntry(
        name="future_snapshot_query",
        description="Query a future registry feature.",
        kind=OperationKind.QUERY,
        input_type=GetRoundInput,
        result_type=Tournament,
        preconditions=(Precondition("future_ready", "Future data is ready."),),
        error_shapes=template_query.error_shapes,
        confirmation_policy=ConfirmationPolicy.NONE,
        service_method="future_snapshot_query",
        audit_operation=None,
    )
    extra_mutation = OperationEntry(
        name="future_change",
        description="Propose a future registry mutation.",
        kind=OperationKind.MUTATION,
        input_type=template_mutation.input_type,
        result_type=Tournament,
        preconditions=template_mutation.preconditions,
        error_shapes=template_mutation.error_shapes,
        confirmation_policy=ConfirmationPolicy.CONFIRM,
        service_method="future_change",
        audit_operation="future.change",
    )
    registry = OperationRegistry((*OPERATION_REGISTRY.entries, extra_query, extra_mutation))
    catalog = ToolCatalog.from_registry(registry)
    assert len(catalog) == len(default_tool_catalog()) + 2
    query_tool = catalog.get("query_future_snapshot_query")
    assert query_tool.kind is ToolKind.QUERY
    assert query_tool.operation == "future_snapshot_query"
    assert query_tool.input_schema == input_schema(extra_query)
    assert "future registry feature" in query_tool.description
    mutation_tool = catalog.get("propose_future_change")
    assert mutation_tool.kind is ToolKind.PROPOSAL
    assert mutation_tool.operation == "future_change"
    assert mutation_tool.input_schema == input_schema(extra_mutation)
    assert "confirmation policy: confirm" in mutation_tool.description.lower()

    changed = dataclasses.replace(extra_query, description="Updated future description.")
    changed_registry = OperationRegistry((*OPERATION_REGISTRY.entries, changed, extra_mutation))
    changed_catalog = ToolCatalog.from_registry(changed_registry)
    assert (
        "Updated future description."
        in changed_catalog.get("query_future_snapshot_query").description
    )


def _discriminator_const(branch: object, field: str) -> str:
    branch_obj = cast("dict[str, Any]", branch)
    properties = cast("dict[str, Any]", branch_obj["properties"])
    selection = cast("dict[str, Any]", properties[field])
    return cast(str, selection["const"])


def test_tool_schemas_expose_grouping_and_strategy_option_discriminators() -> None:
    grouping_schema = schema_for_type(GroupingConfig)
    grouping_branches = grouping_schema["anyOf"]
    assert isinstance(grouping_branches, list)
    modes = {_discriminator_const(branch, "mode") for branch in grouping_branches}
    assert modes == {"rating", "explicit"}

    pairing_schema = schema_for_type(ApplicationPairingOptions)
    pairing_branches = pairing_schema["anyOf"]
    assert isinstance(pairing_branches, list)
    kinds = {_discriminator_const(branch, "kind") for branch in pairing_branches}
    assert kinds == {
        "manual",
        "seeded_random",
        "round_robin",
        "king_of_the_hill",
        "queen_of_the_hill",
        "swiss",
        "quartile",
    }

    plan_strategy_schema = schema_for_type(StrategyOptions)
    plan_branches = plan_strategy_schema["anyOf"]
    assert isinstance(plan_branches, list)
    plan_kinds = {_discriminator_const(branch, "kind") for branch in plan_branches}
    assert plan_kinds == {
        "manual",
        "seeded_random",
        "round_robin",
        "king_of_the_hill",
        "queen_of_the_hill",
        "swiss",
        "quartile",
        "future",
    }


def test_reference_tool_schemas_define_selectors_and_scoping() -> None:
    catalog = default_tool_catalog()
    resolve_division = catalog.get(RESOLVE_DIVISION_TOOL)
    assert resolve_division.input_schema["required"] == ["name"]
    resolve_player = catalog.get(RESOLVE_PLAYER_TOOL)
    properties = resolve_player.input_schema["properties"]
    assert isinstance(properties, dict)
    assert {"name", "display_number", "division_id", "division_name"} <= set(properties)
    assert resolve_player.input_schema["anyOf"] == [
        {"required": ["name"]},
        {"required": ["display_number"]},
    ]
    list_players = catalog.get(LIST_PLAYER_CANDIDATES_TOOL)
    assert list_players.input_schema["required"] == []
    list_divisions = catalog.get(LIST_DIVISION_CANDIDATES_TOOL)
    assert list_divisions.input_schema["required"] == []
