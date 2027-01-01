import dataclasses
import inspect
from collections.abc import Sequence
from dataclasses import MISSING, FrozenInstanceError
from typing import get_args, get_origin, get_type_hints

import pytest

from dornkirk.application import (
    OPERATION_REGISTRY,
    ConfirmationPolicy,
    ErrorCategory,
    ErrorShape,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    OperationEntry,
    OperationKind,
    OperationRegistry,
    PairingError,
    Precondition,
    StaleStateError,
    TournamentNotFoundError,
    TournamentService,
    UnknownOperationError,
    get_operation,
    input_dataclasses,
    list_operations,
)
from dornkirk.domain import InvalidValueError, RoundNotReadyError
from dornkirk.rules import UnsupportedRulesetError

EXPECTED_CLASSIFICATION: dict[str, tuple[OperationKind, ConfirmationPolicy]] = {
    "add_division": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "add_draft_board": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "add_draft_standalone_outcome": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "add_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "add_wespa_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "apply_wespa_player_record": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "assign_player_board": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "audit_history": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "clear_player_board": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "complete_tournament": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "mark_player_new_unrated": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "convert_game_to_bye_forfeit": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "correct_bye_forfeit_spread": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "correct_game_result": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "correct_standalone_outcome_spread": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "create_round": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "create_tournament": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "get_division_rounds": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "get_division_standings": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "get_round": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "get_tournament": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "get_tournament_plan": (OperationKind.QUERY, ConfirmationPolicy.NONE),
    "move_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "pair_round": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "prepare_tournament": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "record_game_result": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "record_make_up_game": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "record_no_show": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "reconfigure_tournament": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "reinstate_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "remove_division": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "remove_draft_board": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "remove_draft_standalone_outcome": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "remove_player": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "rename_division": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "renumber_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "reopen_tournament": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "repair_round": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "reorder_divisions": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "set_draft_board_first_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "set_draft_board_number": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "set_draft_board_players": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "set_draft_round": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "start_round": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
    "start_tournament": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "update_player": (OperationKind.MUTATION, ConfirmationPolicy.NONE),
    "withdraw_player": (OperationKind.MUTATION, ConfirmationPolicy.CONFIRM),
}

EXPECTED_AUDIT_OPERATIONS: dict[str, str | None] = {
    "add_division": "division.add",
    "add_draft_board": "round.board.add",
    "add_draft_standalone_outcome": "round.standalone.add",
    "add_player": "player.add",
    "add_wespa_player": "player.add_verified",
    "apply_wespa_player_record": "player.wespa_verify",
    "assign_player_board": "player.assign_board",
    "clear_player_board": "player.clear_board",
    "audit_history": None,
    "complete_tournament": "tournament.complete",
    "mark_player_new_unrated": "player.wespa_confirm_new",
    "convert_game_to_bye_forfeit": "result.game.convert_to_bye_forfeit",
    "correct_bye_forfeit_spread": "result.bye_forfeit.correct_spread",
    "correct_game_result": "result.game.correct",
    "correct_standalone_outcome_spread": "result.standalone.correct_spread",
    "create_round": "round.create",
    "create_tournament": "tournament.create",
    "get_division_rounds": None,
    "get_division_standings": None,
    "get_round": None,
    "get_tournament": None,
    "get_tournament_plan": None,
    "move_player": "player.move",
    "pair_round": "round.pair",
    "prepare_tournament": "tournament.prepare",
    "record_game_result": "result.game.record",
    "record_make_up_game": "result.make_up.record",
    "record_no_show": "result.no_show.record",
    "reconfigure_tournament": "tournament.reconfigure",
    "reinstate_player": "player.reinstate",
    "remove_division": "division.remove",
    "remove_draft_board": "round.board.remove",
    "remove_draft_standalone_outcome": "round.standalone.remove",
    "remove_player": "player.remove",
    "rename_division": "division.rename",
    "renumber_player": "player.renumber",
    "reopen_tournament": "tournament.reopen",
    "repair_round": "round.repair",
    "reorder_divisions": "division.reorder",
    "set_draft_board_first_player": "round.board.set_first_player",
    "set_draft_board_number": "round.board.set_number",
    "set_draft_board_players": "round.board.set_players",
    "set_draft_round": "round.draft.replace",
    "start_round": "round.start",
    "start_tournament": "tournament.start",
    "update_player": "player.update",
    "withdraw_player": "player.withdraw",
}


def _public_service_methods() -> dict[str, object]:
    return {
        name: member
        for name, member in inspect.getmembers(TournamentService, predicate=inspect.isfunction)
        if not name.startswith("_")
    }


def _is_sequence_annotation(annotation: object) -> bool:
    return get_origin(annotation) is Sequence or get_origin(annotation) is list


def _contract_annotation_matches(actual: object, expected: object) -> bool:
    if _is_sequence_annotation(expected) and get_origin(actual) is tuple:
        actual_args = get_args(actual)
        expected_args = get_args(expected)
        return (
            len(actual_args) == 2
            and actual_args[1] is Ellipsis
            and len(expected_args) == 1
            and actual_args[0] == expected_args[0]
        )
    return actual == expected


def test_registry_covers_exactly_public_service_methods() -> None:
    methods = _public_service_methods()
    registry_names = set(OPERATION_REGISTRY.names())

    assert len(methods) == 47
    assert registry_names == set(methods)
    assert len(registry_names) == len(OPERATION_REGISTRY) == len(methods)
    for entry in OPERATION_REGISTRY:
        assert entry.service_method == entry.name
        assert entry.name in methods


def test_registry_kind_and_confirmation_policy_classification() -> None:
    actual = {entry.name: (entry.kind, entry.confirmation_policy) for entry in OPERATION_REGISTRY}
    assert actual == EXPECTED_CLASSIFICATION
    for entry in OPERATION_REGISTRY:
        if entry.kind is OperationKind.QUERY:
            assert entry.is_query and not entry.is_mutation
        else:
            assert entry.is_mutation and not entry.is_query


def test_registry_maps_audit_operations_consistently() -> None:
    actual = {entry.name: entry.audit_operation for entry in OPERATION_REGISTRY}
    assert actual == EXPECTED_AUDIT_OPERATIONS


def test_registry_list_and_lookup_are_deterministic_and_immutable() -> None:
    first = list_operations()
    second = OPERATION_REGISTRY.list_operations()
    assert first == second
    assert tuple(entry.name for entry in first) == tuple(sorted(entry.name for entry in first))
    assert list_operations() == first
    assert list_operations(OperationKind.QUERY) == tuple(
        entry for entry in first if entry.kind is OperationKind.QUERY
    )
    assert list_operations(OperationKind.MUTATION) == tuple(
        entry for entry in first if entry.kind is OperationKind.MUTATION
    )

    for entry in first:
        assert get_operation(entry.name) is entry
        assert OPERATION_REGISTRY.get(entry.name) is entry
        assert entry.name in OPERATION_REGISTRY
    assert "not_an_operation" not in OPERATION_REGISTRY
    assert tuple(iter(OPERATION_REGISTRY)) == first

    with pytest.raises(UnknownOperationError) as error:
        get_operation("not_an_operation")
    assert error.value.name == "not_an_operation"
    assert error.value.operation == "not_an_operation"
    assert "not_an_operation" in str(error.value)

    sample = first[0]
    with pytest.raises(FrozenInstanceError):
        sample.description = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        OPERATION_REGISTRY.entries = ()  # type: ignore[misc]

    with pytest.raises(ValueError, match="duplicate operation name"):
        OperationRegistry((sample, sample))
    assert len(OperationRegistry((sample,))) == 1


def test_registry_input_and_result_contracts_match_service_methods() -> None:
    for entry in OPERATION_REGISTRY:
        method = getattr(TournamentService, entry.name)
        signature = inspect.signature(method)
        hints = get_type_hints(method)

        semantic_parameters = [
            parameter
            for parameter in signature.parameters.values()
            if parameter.name not in {"self", "context"}
        ]
        assert "context" not in {parameter.name for parameter in semantic_parameters}

        assert dataclasses.is_dataclass(entry.input_type)
        assert entry.input_type.__dataclass_params__.frozen  # type: ignore[attr-defined]
        input_fields = dataclasses.fields(entry.input_type)
        assert [field.name for field in input_fields] == [
            parameter.name for parameter in semantic_parameters
        ]
        assert "context" not in {field.name for field in input_fields}
        input_hints = get_type_hints(entry.input_type)

        for parameter, field in zip(semantic_parameters, input_fields, strict=True):
            actual_hint = input_hints[field.name]
            expected_hint = hints[parameter.name]
            assert _contract_annotation_matches(actual_hint, expected_hint), (
                f"{entry.name}.{parameter.name}: {actual_hint!r} != {expected_hint!r}"
            )

            actual_required = field.default is MISSING and field.default_factory is MISSING
            expected_required = parameter.default is inspect.Parameter.empty
            assert actual_required is expected_required, (
                f"{entry.name}.{parameter.name} required/default mismatch"
            )
            if not expected_required:
                assert field.default == parameter.default, (
                    f"{entry.name}.{parameter.name} default mismatch"
                )

        assert entry.result_type == hints["return"], entry.name


def test_registry_exposes_typed_preconditions_and_error_shapes() -> None:
    for entry in OPERATION_REGISTRY:
        assert entry.description.strip()
        assert entry.preconditions
        assert len({precondition.name for precondition in entry.preconditions}) == len(
            entry.preconditions
        )
        for precondition in entry.preconditions:
            assert isinstance(precondition, Precondition)
            assert precondition.name.strip()
            assert precondition.description.strip()

        assert entry.error_shapes == entry.errors
        assert entry.error_shapes
        assert len({shape.error_type for shape in entry.error_shapes}) == len(entry.error_shapes)
        for shape in entry.error_shapes:
            assert isinstance(shape, ErrorShape)
            assert issubclass(shape.error_type, Exception)
            assert isinstance(shape.category, ErrorCategory)
            assert shape.description.strip()

        error_types = {shape.error_type for shape in entry.error_shapes}
        assert InvalidOperationInputError in error_types
        if entry.name not in {"create_tournament", "prepare_tournament"}:
            assert TournamentNotFoundError in error_types
        if entry.is_mutation and entry.name not in {"create_tournament", "prepare_tournament"}:
            assert StaleStateError in error_types

    assert PairingError in {shape.error_type for shape in get_operation("pair_round").error_shapes}
    assert UnsupportedRulesetError in {
        shape.error_type for shape in get_operation("get_division_standings").error_shapes
    }
    assert UnsupportedRulesetError in {
        shape.error_type for shape in get_operation("pair_round").error_shapes
    }
    assert RoundNotReadyError in {
        shape.error_type for shape in get_operation("start_round").error_shapes
    }
    assert InvalidValueError in {
        shape.error_type for shape in get_operation("convert_game_to_bye_forfeit").error_shapes
    }
    categories = {
        entry.name: {shape.error_type: shape.category for shape in entry.error_shapes}
        for entry in OPERATION_REGISTRY
    }
    assert categories["pair_round"][PairingError] is ErrorCategory.PAIRING
    assert categories["get_division_standings"][UnsupportedRulesetError] is ErrorCategory.RULES
    assert categories["get_tournament"][TournamentNotFoundError] is ErrorCategory.NOT_FOUND
    assert categories["add_division"][StaleStateError] is ErrorCategory.STATE_CONFLICT


def test_registry_access_does_not_execute_or_mutate_service_state() -> None:
    repository = InMemoryTournamentRepository()
    service = TournamentService(repository)

    assert len(list_operations()) == len(input_dataclasses()) == 47
    for entry in OPERATION_REGISTRY:
        assert get_operation(entry.name) is entry

    with pytest.raises(TournamentNotFoundError):
        service.get_tournament()
    with pytest.raises(TournamentNotFoundError):
        service.audit_history()


def test_operation_entry_rejects_inconsistent_metadata() -> None:
    valid = get_operation("get_tournament")
    with pytest.raises(ValueError, match="description"):
        OperationEntry(
            name=valid.name,
            description="",
            kind=valid.kind,
            input_type=valid.input_type,
            result_type=valid.result_type,
            preconditions=valid.preconditions,
            error_shapes=valid.error_shapes,
            confirmation_policy=valid.confirmation_policy,
            service_method=valid.service_method,
            audit_operation=None,
        )
    with pytest.raises(ValueError, match="service_method"):
        OperationEntry(
            name=valid.name,
            description=valid.description,
            kind=valid.kind,
            input_type=valid.input_type,
            result_type=valid.result_type,
            preconditions=valid.preconditions,
            error_shapes=valid.error_shapes,
            confirmation_policy=valid.confirmation_policy,
            service_method="other",
            audit_operation=None,
        )
    mutation = get_operation("add_division")
    with pytest.raises(ValueError, match="audit operation"):
        OperationEntry(
            name=mutation.name,
            description=mutation.description,
            kind=mutation.kind,
            input_type=mutation.input_type,
            result_type=mutation.result_type,
            preconditions=mutation.preconditions,
            error_shapes=mutation.error_shapes,
            confirmation_policy=mutation.confirmation_policy,
            service_method=mutation.service_method,
            audit_operation=None,
        )
