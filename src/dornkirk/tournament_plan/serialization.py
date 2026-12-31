"""TOML authoring/emission and canonical JSON serialization for plans.

TOML parsing uses the standard library ``tomllib`` and never writes or accesses
the network. Canonical JSON is deterministic and suitable for persistence and
SHA-256 plan digests. Deterministic TOML emission is intended for human-readable
export.

Documented TOML shape and defaults:

- ``plan_version = 1`` is required at the top level.
- ``[tournament]`` requires ``name``, ``planned_rounds``, and
  ``ruleset = { identifier, version }``; ``default_bye_spread`` defaults to
  ``100`` and ``default_forfeit_spread`` defaults to ``-100``.
- ``[[players]]`` entries require ``key`` and ``name`` and optionally carry
  ``wespa_id``, ``rating`` (non-negative integer), and ``country``. Player keys
  and WESPA ids must be unique; duplicate player names are allowed because keys
  are the plan-local identifiers.
- ``[grouping]`` has ``mode = "rating"`` (optional ``group_size``,
  ``merge_remainder = true`` by default, and ``name_prefix = "Division"`` by
  default) or ``mode = "explicit"`` with ordered
  ``[[grouping.divisions]]`` tables containing ``key``, ``name``, and
  ``players``.
- ``[[schedule]]`` entries have optional ``division = "all"`` (the default) or
  a named division key, optional ``rounds`` (an inclusive ``"1-7"`` range, a
  comma list, an array of integers/ranges, or ``"all"``; omitted means all
  planned rounds), required ``strategy``, optional ``strategy_version = "1"``,
  optional non-negative ``as_of_round``, and optional ``options``. ``manual``
  options accept ordered ``boards`` arrays of
  ``{ players = [p1, p2], first_player = p1 }`` plus ``byes``;
  ``seeded_random`` accepts optional integer ``seed``; ``round_robin`` accepts
  no options; ``king_of_the_hill``/``queen_of_the_hill`` accept optional
  integer ``seed``; ``swiss`` accepts non-negative ``allowed_repeats`` and
  optional ``seed``; ``quartile`` accepts optional positive
  ``block_start_round`` and ``seed``; unknown future strategies preserve
  arbitrary TOML/JSON-compatible option tables.
- Unsupported known strategy versions and unknown fields are rejected.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from dornkirk.tournament_plan.errors import PlanParseError, PlanValidationError
from dornkirk.tournament_plan.models import (
    PLAN_VERSION,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    GroupingConfig,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    PlanOptionValue,
    PlanPlayer,
    PlayerDetails,
    QuartileOptions,
    QueenOfTheHillOptions,
    RatingGroupingConfig,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    RulesetRef,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyOptions,
    StrategyRef,
    SwissOptions,
    TournamentPlan,
)
from dornkirk.tournament_plan.schedule import resolve_plan

_TOP_LEVEL_FIELDS = frozenset({"plan_version", "tournament", "players", "grouping", "schedule"})
_TOURNAMENT_FIELDS = frozenset(
    {
        "name",
        "planned_rounds",
        "ruleset",
        "default_bye_spread",
        "default_forfeit_spread",
    }
)
_RULESET_FIELDS = frozenset({"identifier", "version"})
_PLAYER_FIELDS = frozenset({"key", "name", "wespa_id", "rating", "country"})
_RATING_GROUPING_FIELDS = frozenset({"mode", "group_size", "merge_remainder", "name_prefix"})
_EXPLICIT_GROUPING_FIELDS = frozenset({"mode", "divisions"})
_EXPLICIT_DIVISION_FIELDS = frozenset({"key", "name", "players"})
_SCHEDULE_FIELDS = frozenset(
    {"division", "rounds", "strategy", "strategy_version", "options", "as_of_round"}
)
_MANUAL_OPTION_FIELDS = frozenset({"boards", "byes"})
_MANUAL_BOARD_FIELDS = frozenset({"players", "first_player"})
_SEEDED_RANDOM_OPTION_FIELDS = frozenset({"seed"})
_KING_QUEEN_OPTION_FIELDS = frozenset({"seed"})
_SWISS_OPTION_FIELDS = frozenset({"allowed_repeats", "seed"})
_QUARTILE_OPTION_FIELDS = frozenset({"block_start_round", "seed"})
_KNOWN_STRATEGY_VERSIONS = {
    "manual": "1",
    "seeded_random": "1",
    "round_robin": "1",
    "king_of_the_hill": "1",
    "queen_of_the_hill": "1",
    "swiss": "1",
    "quartile": "1",
}

_DIGITS_RE = re.compile(r"[0-9]+")
_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")


def _join(path: str, field: str) -> str:
    return field if not path else f"{path}.{field}"


def _table(value: object, path: str) -> Mapping[object, object]:
    if not isinstance(value, Mapping):
        raise PlanValidationError(path, "must be a table")
    return value


def _array(value: object, path: str) -> list[object]:
    if not isinstance(value, (list, tuple)):
        raise PlanValidationError(path, "must be an array")
    return list(value)


def _required(table: Mapping[object, object], field: str, path: str) -> object:
    if field not in table:
        raise PlanValidationError(_join(path, field), f"missing required field '{field}'")
    return table[field]


def _check_fields(table: Mapping[object, object], allowed: frozenset[str], path: str) -> None:
    for key in table:
        if not isinstance(key, str):
            raise PlanValidationError(path, "table keys must be strings")
        if key not in allowed:
            raise PlanValidationError(_join(path, key), f"unknown field '{key}'")


def _string(value: object, path: str, label: str = "value") -> str:
    if not isinstance(value, str):
        raise PlanValidationError(path, f"{label} must be a string")
    if not value.strip():
        raise PlanValidationError(path, f"{label} must not be empty")
    return value


def _optional_string(value: object, path: str, label: str) -> str | None:
    if value is None:
        return None
    return _string(value, path, label)


def _integer(value: object, path: str, label: str = "value") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanValidationError(path, f"{label} must be an integer")
    return value


def _positive_integer(value: object, path: str, label: str = "value") -> int:
    integer = _integer(value, path, label)
    if integer <= 0:
        raise PlanValidationError(path, f"{label} must be a positive integer")
    return integer


def _boolean(value: object, path: str, label: str = "value") -> bool:
    if not isinstance(value, bool):
        raise PlanValidationError(path, f"{label} must be a boolean")
    return value


def _parse_player(table_value: object, path: str) -> PlanPlayer:
    table = _table(table_value, path)
    _check_fields(table, _PLAYER_FIELDS, path)
    key = _string(_required(table, "key", path), _join(path, "key"), "player key")
    name = _string(_required(table, "name", path), _join(path, "name"), "player name")
    wespa_id = _optional_string(table.get("wespa_id"), _join(path, "wespa_id"), "WESPA id")
    rating_value = table.get("rating")
    rating: int | None
    if rating_value is None:
        rating = None
    else:
        rating = _integer(rating_value, _join(path, "rating"), "rating")
        if rating < 0:
            raise PlanValidationError(
                _join(path, "rating"), "rating must be a non-negative integer"
            )
    country = _optional_string(table.get("country"), _join(path, "country"), "country")
    return PlanPlayer(
        key=key,
        details=PlayerDetails(
            name=name,
            wespa_id=wespa_id,
            rating=rating,
            country=country,
        ),
    )


def _parse_grouping(table_value: object) -> GroupingConfig:
    path = "grouping"
    table = _table(table_value, path)
    mode = _string(_required(table, "mode", path), "grouping.mode", "grouping mode")
    if mode == "rating":
        _check_fields(table, _RATING_GROUPING_FIELDS, path)
        group_size_value = table.get("group_size")
        group_size: int | None
        if group_size_value is None:
            group_size = None
        else:
            group_size = _positive_integer(group_size_value, "grouping.group_size", "group size")
        merge_remainder = _boolean(
            table.get("merge_remainder", True),
            "grouping.merge_remainder",
            "merge_remainder",
        )
        name_prefix = _string(
            table.get("name_prefix", "Division"),
            "grouping.name_prefix",
            "name prefix",
        )
        return RatingGroupingConfig(
            group_size=group_size,
            merge_remainder=merge_remainder,
            name_prefix=name_prefix,
        )
    if mode == "explicit":
        _check_fields(table, _EXPLICIT_GROUPING_FIELDS, path)
        raw_divisions = _array(_required(table, "divisions", path), "grouping.divisions")
        if not raw_divisions:
            raise PlanValidationError(
                "grouping.divisions", "explicit grouping requires at least one division"
            )
        divisions: list[ExplicitDivisionConfig] = []
        seen_keys: set[str] = set()
        seen_names: set[str] = set()
        for index, raw_division in enumerate(raw_divisions):
            division_path = f"grouping.divisions[{index}]"
            division_table = _table(raw_division, division_path)
            _check_fields(division_table, _EXPLICIT_DIVISION_FIELDS, division_path)
            key = _string(
                _required(division_table, "key", division_path),
                f"{division_path}.key",
                "division key",
            )
            name = _string(
                _required(division_table, "name", division_path),
                f"{division_path}.name",
                "division name",
            )
            raw_players = _array(
                _required(division_table, "players", division_path),
                f"{division_path}.players",
            )
            if not raw_players:
                raise PlanValidationError(
                    f"{division_path}.players",
                    "an explicit division must contain at least one player",
                )
            players = tuple(
                _string(item, f"{division_path}.players[{player_index}]", "player key")
                for player_index, item in enumerate(raw_players)
            )
            if key in seen_keys:
                raise PlanValidationError(f"{division_path}.key", f"duplicate division key '{key}'")
            seen_keys.add(key)
            folded_name = name.casefold()
            if folded_name in seen_names:
                raise PlanValidationError(
                    f"{division_path}.name", f"duplicate division name '{name}'"
                )
            seen_names.add(folded_name)
            divisions.append(ExplicitDivisionConfig(key=key, name=name, players=players))
        return ExplicitGroupingConfig(divisions=tuple(divisions))
    raise PlanValidationError(
        "grouping.mode", f"unsupported grouping mode '{mode}'; expected 'rating' or 'explicit'"
    )


def _parse_round_string(text: str, planned_rounds: int, path: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            raise PlanValidationError(path, "round selector contains an empty item")
        if "-" in part:
            if part.count("-") != 1:
                raise PlanValidationError(path, f"invalid round range '{part}'")
            left, right = part.split("-", maxsplit=1)
            left = left.strip()
            right = right.strip()
            if not _DIGITS_RE.fullmatch(left) or not _DIGITS_RE.fullmatch(right):
                raise PlanValidationError(path, f"invalid round range '{part}'")
            start = int(left)
            end = int(right)
            if start <= 0 or end <= 0:
                raise PlanValidationError(path, "round numbers must be positive integers")
            if start > end:
                raise PlanValidationError(path, f"round range start {start} exceeds end {end}")
        else:
            if not _DIGITS_RE.fullmatch(part):
                raise PlanValidationError(path, f"invalid round number '{part}'")
            start = end = int(part)
            if start <= 0:
                raise PlanValidationError(path, "round numbers must be positive integers")
        if end > planned_rounds:
            raise PlanValidationError(path, f"round {end} exceeds planned_rounds {planned_rounds}")
        ranges.append((start, end))
    return ranges


def _parse_round_selector(value: object, planned_rounds: int, path: str) -> RoundSelector:
    raw_ranges: list[tuple[int, int]]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise PlanValidationError(path, "round selector must not be empty")
        if text.casefold() == "all":
            return RoundSelector.every_round()
        raw_ranges = _parse_round_string(text, planned_rounds, path)
    elif isinstance(value, bool):
        raise PlanValidationError(path, "round selector must be a range string or array")
    elif isinstance(value, int):
        raw_ranges = _parse_round_string(str(value), planned_rounds, path)
    elif isinstance(value, (list, tuple)):
        if not value:
            raise PlanValidationError(path, "round selector must not be empty")
        raw_ranges = []
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if isinstance(item, bool):
                raise PlanValidationError(item_path, "round value must be an integer or range")
            if isinstance(item, int):
                raw_ranges.extend(_parse_round_string(str(item), planned_rounds, item_path))
            elif isinstance(item, str):
                text = item.strip()
                if not text:
                    raise PlanValidationError(item_path, "round selector must not be empty")
                if text.casefold() == "all":
                    raise PlanValidationError(
                        item_path, "'all' cannot be combined with other round selectors"
                    )
                raw_ranges.extend(_parse_round_string(text, planned_rounds, item_path))
            else:
                raise PlanValidationError(
                    item_path, "round value must be an integer or range string"
                )
    else:
        raise PlanValidationError(path, "round selector must be a range string or array")

    try:
        selector = RoundSelector(
            ranges=tuple(RoundRange(start=start, end=end) for start, end in raw_ranges)
        )
    except PlanValidationError as exc:
        raise PlanValidationError(path, exc.message) from None
    return selector


def _parse_manual_options(table_value: Mapping[object, object], path: str) -> ManualOptions:
    _check_fields(table_value, _MANUAL_OPTION_FIELDS, path)
    raw_boards = _array(table_value.get("boards", []), f"{path}.boards")
    boards: list[ManualBoard] = []
    for index, raw_board in enumerate(raw_boards):
        board_path = f"{path}.boards[{index}]"
        board_table = _table(raw_board, board_path)
        _check_fields(board_table, _MANUAL_BOARD_FIELDS, board_path)
        raw_players = _array(_required(board_table, "players", board_path), f"{board_path}.players")
        if len(raw_players) != 2:
            raise PlanValidationError(
                f"{board_path}.players", "each board must list exactly two players"
            )
        players = (
            _string(raw_players[0], f"{board_path}.players[0]", "player key"),
            _string(raw_players[1], f"{board_path}.players[1]", "player key"),
        )
        first_player = _string(
            _required(board_table, "first_player", board_path),
            f"{board_path}.first_player",
            "first-player key",
        )
        boards.append(ManualBoard(players=players, first_player=first_player))
    raw_byes = _array(table_value.get("byes", []), f"{path}.byes")
    byes = tuple(
        _string(item, f"{path}.byes[{index}]", "bye player key")
        for index, item in enumerate(raw_byes)
    )
    return ManualOptions(boards=tuple(boards), byes=byes)


def _optional_option_seed(options_table: Mapping[object, object], path: str) -> int | None:
    seed_value = options_table.get("seed")
    if seed_value is None:
        return None
    return _integer(seed_value, f"{path}.seed", "seed")


def _parse_schedule_entry(table_value: object, planned_rounds: int, path: str) -> ScheduleEntry:
    table = _table(table_value, path)
    _check_fields(table, _SCHEDULE_FIELDS, path)

    division_value = table.get("division", "all")
    if division_value is None:
        division_key: str | None = None
    elif isinstance(division_value, str):
        if division_value == "all":
            division_key = None
        else:
            division_key = _string(division_value, f"{path}.division", "division filter")
    else:
        raise PlanValidationError(
            f"{path}.division", "division filter must be 'all' or a division key"
        )

    if "rounds" in table:
        rounds = _parse_round_selector(table["rounds"], planned_rounds, f"{path}.rounds")
    else:
        rounds = RoundSelector.every_round()

    as_of_value = table.get("as_of_round")
    as_of_round: int | None
    if as_of_value is None:
        as_of_round = None
    else:
        as_of_round = _integer(as_of_value, f"{path}.as_of_round", "as_of_round")
        if as_of_round < 0:
            raise PlanValidationError(
                f"{path}.as_of_round", "as_of_round must be a non-negative integer"
            )

    strategy_identifier = _string(
        _required(table, "strategy", path), f"{path}.strategy", "strategy identifier"
    )
    version_value = table.get("strategy_version", "1")
    if version_value is None:
        raise PlanValidationError(f"{path}.strategy_version", "strategy version must be a string")
    strategy_version = _string(version_value, f"{path}.strategy_version", "strategy version")
    strategy = StrategyRef(strategy_identifier, strategy_version)

    raw_options_value = table.get("options", {})
    options_table = _table(raw_options_value, f"{path}.options")
    options_path = f"{path}.options"
    expected_version = _KNOWN_STRATEGY_VERSIONS.get(strategy_identifier)
    options: StrategyOptions
    if expected_version is not None:
        if strategy_version != expected_version:
            raise PlanValidationError(
                f"{path}.strategy_version",
                f"unsupported version '{strategy_version}' for strategy "
                f"'{strategy_identifier}'; supported: {expected_version}",
            )
        if strategy_identifier == "manual":
            options = _parse_manual_options(options_table, options_path)
        elif strategy_identifier == "seeded_random":
            _check_fields(options_table, _SEEDED_RANDOM_OPTION_FIELDS, options_path)
            options = SeededRandomOptions(seed=_optional_option_seed(options_table, options_path))
        elif strategy_identifier in {"king_of_the_hill", "queen_of_the_hill"}:
            _check_fields(options_table, _KING_QUEEN_OPTION_FIELDS, options_path)
            seed = _optional_option_seed(options_table, options_path)
            if strategy_identifier == "king_of_the_hill":
                options = KingOfTheHillOptions(seed=seed)
            else:
                options = QueenOfTheHillOptions(seed=seed)
        elif strategy_identifier == "swiss":
            _check_fields(options_table, _SWISS_OPTION_FIELDS, options_path)
            allowed_value = options_table.get("allowed_repeats", 0)
            allowed_repeats = _integer(
                allowed_value, f"{options_path}.allowed_repeats", "allowed_repeats"
            )
            if allowed_repeats < 0:
                raise PlanValidationError(
                    f"{options_path}.allowed_repeats",
                    "allowed_repeats must be a non-negative integer",
                )
            options = SwissOptions(
                allowed_repeats=allowed_repeats,
                seed=_optional_option_seed(options_table, options_path),
            )
        elif strategy_identifier == "quartile":
            _check_fields(options_table, _QUARTILE_OPTION_FIELDS, options_path)
            block_value = options_table.get("block_start_round")
            block_start_round: int | None
            if block_value is None:
                block_start_round = None
            else:
                block_start_round = _positive_integer(
                    block_value,
                    f"{options_path}.block_start_round",
                    "block_start_round",
                )
            options = QuartileOptions(
                block_start_round=block_start_round,
                seed=_optional_option_seed(options_table, options_path),
            )
        else:
            _check_fields(options_table, frozenset(), options_path)
            options = RoundRobinOptions()
    else:
        try:
            options = FutureStrategyOptions(cast("Mapping[str, PlanOptionValue]", options_table))
        except PlanValidationError as exc:
            raise PlanValidationError(options_path, exc.message) from None

    return ScheduleEntry(
        division_key=division_key,
        rounds=rounds,
        strategy=strategy,
        options=options,
        as_of_round=as_of_round,
    )


def _plan_from_mapping(document: object) -> TournamentPlan:
    root = _table(document, "<plan>")
    _check_fields(root, _TOP_LEVEL_FIELDS, "")
    version_value = _required(root, "plan_version", "")
    version = _integer(version_value, "plan_version", "plan version")
    if version != PLAN_VERSION:
        raise PlanValidationError(
            "plan_version",
            f"unsupported plan version {version}; only version {PLAN_VERSION} is supported",
        )

    tournament_path = "tournament"
    tournament_table = _table(_required(root, "tournament", ""), tournament_path)
    _check_fields(tournament_table, _TOURNAMENT_FIELDS, tournament_path)
    name = _string(
        _required(tournament_table, "name", tournament_path),
        "tournament.name",
        "tournament name",
    )
    planned_rounds = _positive_integer(
        _required(tournament_table, "planned_rounds", tournament_path),
        "tournament.planned_rounds",
        "planned rounds",
    )
    ruleset_table = _table(
        _required(tournament_table, "ruleset", tournament_path),
        "tournament.ruleset",
    )
    _check_fields(ruleset_table, _RULESET_FIELDS, "tournament.ruleset")
    ruleset = RulesetRef(
        identifier=_string(
            _required(ruleset_table, "identifier", "tournament.ruleset"),
            "tournament.ruleset.identifier",
            "ruleset identifier",
        ),
        version=_string(
            _required(ruleset_table, "version", "tournament.ruleset"),
            "tournament.ruleset.version",
            "ruleset version",
        ),
    )
    default_bye_spread = _integer(
        tournament_table.get("default_bye_spread", 100),
        "tournament.default_bye_spread",
        "default bye spread",
    )
    default_forfeit_spread = _integer(
        tournament_table.get("default_forfeit_spread", -100),
        "tournament.default_forfeit_spread",
        "default forfeit spread",
    )

    raw_players = _array(_required(root, "players", ""), "players")
    if not raw_players:
        raise PlanValidationError("players", "at least one player is required")
    players: list[PlanPlayer] = []
    seen_keys: set[str] = set()
    seen_wespa_ids: set[str] = set()
    for index, raw_player in enumerate(raw_players):
        player = _parse_player(raw_player, f"players[{index}]")
        if player.key in seen_keys:
            raise PlanValidationError(
                f"players[{index}].key", f"duplicate player key '{player.key}'"
            )
        seen_keys.add(player.key)
        wespa_id = player.details.wespa_id
        if wespa_id is not None:
            if wespa_id in seen_wespa_ids:
                raise PlanValidationError(
                    f"players[{index}].wespa_id",
                    f"duplicate WESPA id '{wespa_id}'",
                )
            seen_wespa_ids.add(wespa_id)
        players.append(player)

    grouping = _parse_grouping(_required(root, "grouping", ""))

    raw_schedule = _array(_required(root, "schedule", ""), "schedule")
    entries = tuple(
        _parse_schedule_entry(raw_entry, planned_rounds, f"schedule[{index}]")
        for index, raw_entry in enumerate(raw_schedule)
    )

    return TournamentPlan(
        name=name,
        planned_rounds=planned_rounds,
        ruleset=ruleset,
        players=tuple(players),
        grouping=grouping,
        schedule=ScheduleConfig(entries=entries),
        plan_version=version,
        default_bye_spread=default_bye_spread,
        default_forfeit_spread=default_forfeit_spread,
    )


def _parse_document(document: object) -> TournamentPlan:
    plan = _plan_from_mapping(document)
    resolve_plan(plan)
    return plan


class _DuplicateJsonKey(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(key)


def _json_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey(key)
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise PlanParseError("<json>", f"non-finite JSON number '{value}' is not allowed")


def parse_plan_toml(text: str) -> TournamentPlan:
    """Parse and fully validate a plan from TOML text.

    Raises ``PlanParseError`` for malformed TOML and ``PlanValidationError`` for
    invalid fields, references, grouping, or schedule coverage.
    """
    if not isinstance(text, str):
        raise PlanParseError("<toml>", "TOML plan text must be a string")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PlanParseError("<toml>", f"invalid TOML: {exc}") from exc
    return _parse_document(document)


def load_plan_toml(path: str | Path) -> TournamentPlan:
    """Read and parse a TOML plan file from ``path`` without writing anything."""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PlanParseError(str(file_path), f"cannot read TOML plan: {exc}") from exc
    return parse_plan_toml(text)


def parse_plan_json(text: str) -> TournamentPlan:
    """Parse and fully validate a plan from canonical or TOML-shaped JSON text."""
    if not isinstance(text, str):
        raise PlanParseError("<json>", "JSON plan text must be a string")
    try:
        document = json.loads(
            text,
            object_pairs_hook=_json_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except _DuplicateJsonKey as exc:
        raise PlanParseError("<json>", f"duplicate JSON object key '{exc.key}'") from exc
    except json.JSONDecodeError as exc:
        raise PlanParseError(
            "<json>",
            f"invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}",
        ) from exc
    return _parse_document(document)


def _plan_option_to_json(value: PlanOptionValue) -> object:
    if isinstance(value, Mapping):
        return {key: _plan_option_to_json(item) for key, item in sorted(value.items())}
    if isinstance(value, tuple):
        return [_plan_option_to_json(item) for item in value]
    return value


def _options_to_mapping(options: StrategyOptions) -> dict[str, object]:
    if isinstance(options, ManualOptions):
        return {
            "boards": [
                {
                    "players": list(board.players),
                    "first_player": board.first_player,
                }
                for board in options.boards
            ],
            "byes": list(options.byes),
        }
    if isinstance(options, SeededRandomOptions):
        return {} if options.seed is None else {"seed": options.seed}
    if isinstance(options, RoundRobinOptions):
        return {}
    if isinstance(options, (KingOfTheHillOptions, QueenOfTheHillOptions)):
        return {} if options.seed is None else {"seed": options.seed}
    if isinstance(options, SwissOptions):
        mapping: dict[str, object] = {"allowed_repeats": options.allowed_repeats}
        if options.seed is not None:
            mapping["seed"] = options.seed
        return mapping
    if isinstance(options, QuartileOptions):
        quartile_mapping: dict[str, object] = {}
        if options.block_start_round is not None:
            quartile_mapping["block_start_round"] = options.block_start_round
        if options.seed is not None:
            quartile_mapping["seed"] = options.seed
        return quartile_mapping
    return _plan_option_to_json(options.values)  # type: ignore[return-value]


def _format_round_selector(selector: RoundSelector) -> str:
    if selector.all_rounds:
        return "all"
    parts: list[str] = []
    for round_range in selector.ranges:
        if round_range.start == round_range.end:
            parts.append(str(round_range.start))
        else:
            parts.append(f"{round_range.start}-{round_range.end}")
    return ",".join(parts)


def plan_to_mapping(plan: TournamentPlan) -> dict[str, object]:
    """Return the canonical JSON-compatible mapping for ``plan``."""
    players: list[dict[str, object]] = []
    for player in plan.players:
        entry: dict[str, object] = {
            "key": player.key,
            "name": player.details.name,
        }
        if player.details.wespa_id is not None:
            entry["wespa_id"] = player.details.wespa_id
        if player.details.rating is not None:
            entry["rating"] = player.details.rating
        if player.details.country is not None:
            entry["country"] = player.details.country
        players.append(entry)

    if isinstance(plan.grouping, RatingGroupingConfig):
        grouping: dict[str, object] = {
            "mode": "rating",
            "merge_remainder": plan.grouping.merge_remainder,
            "name_prefix": plan.grouping.name_prefix,
        }
        if plan.grouping.group_size is not None:
            grouping["group_size"] = plan.grouping.group_size
    else:
        grouping = {
            "mode": "explicit",
            "divisions": [
                {
                    "key": division.key,
                    "name": division.name,
                    "players": list(division.players),
                }
                for division in plan.grouping.divisions
            ],
        }

    schedule: list[dict[str, object]] = []
    for item in plan.schedule.entries:
        schedule_entry: dict[str, object] = {
            "division": item.division_key if item.division_key is not None else "all",
            "rounds": _format_round_selector(item.rounds),
            "strategy": item.strategy.identifier,
            "strategy_version": item.strategy.version,
        }
        if item.as_of_round is not None:
            schedule_entry["as_of_round"] = item.as_of_round
        options = _options_to_mapping(item.options)
        if options:
            schedule_entry["options"] = options
        schedule.append(schedule_entry)

    return {
        "plan_version": plan.plan_version,
        "tournament": {
            "name": plan.name,
            "planned_rounds": plan.planned_rounds,
            "ruleset": {
                "identifier": plan.ruleset.identifier,
                "version": plan.ruleset.version,
            },
            "default_bye_spread": plan.default_bye_spread,
            "default_forfeit_spread": plan.default_forfeit_spread,
        },
        "players": players,
        "grouping": grouping,
        "schedule": schedule,
    }


def serialize_plan_json(plan: TournamentPlan) -> str:
    """Serialize ``plan`` to compact deterministic canonical JSON."""
    return json.dumps(
        plan_to_mapping(plan),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def plan_digest(plan: TournamentPlan) -> str:
    """Return the SHA-256 hex digest of the canonical plan JSON."""
    return hashlib.sha256(serialize_plan_json(plan).encode("utf-8")).hexdigest()


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_key(value: str) -> str:
    if _BARE_KEY_RE.fullmatch(value):
        return value
    return _toml_string(value)


def _toml_inline_value(value: object) -> str:
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PlanValidationError("options", "option float values must be finite")
        return repr(value)
    if isinstance(value, (tuple, list)):
        return "[" + ", ".join(_toml_inline_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        parts = [
            f"{_toml_key(str(key))} = {_toml_inline_value(item)}"
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        ]
        return "{ " + ", ".join(parts) + " }" if parts else "{}"
    raise PlanValidationError(
        "options", f"cannot emit unsupported TOML option value {type(value).__name__}"
    )


def _emit_future_option_table(
    lines: list[str],
    path_parts: tuple[str, ...],
    values: Mapping[str, PlanOptionValue],
) -> None:
    lines.append("")
    lines.append("[" + ".".join(_toml_key(part) for part in path_parts) + "]")
    nested: list[tuple[str, Mapping[str, PlanOptionValue]]] = []
    for key in sorted(values):
        item = values[key]
        if isinstance(item, Mapping):
            nested.append((key, item))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_inline_value(item)}")
    for key, item in nested:
        _emit_future_option_table(lines, (*path_parts, key), item)


def _emit_options(lines: list[str], options: StrategyOptions) -> None:
    if isinstance(options, ManualOptions):
        if not options.boards and not options.byes:
            return
        lines.append("")
        lines.append("[schedule.options]")
        lines.append(f"byes = {_toml_inline_value(options.byes)}")
        for board in options.boards:
            lines.append("")
            lines.append("[[schedule.options.boards]]")
            lines.append(f"players = {_toml_inline_value(board.players)}")
            lines.append(f"first_player = {_toml_string(board.first_player)}")
        return
    if isinstance(options, SeededRandomOptions):
        if options.seed is not None:
            lines.append("")
            lines.append("[schedule.options]")
            lines.append(f"seed = {options.seed}")
        return
    if isinstance(options, RoundRobinOptions):
        return
    if isinstance(options, (KingOfTheHillOptions, QueenOfTheHillOptions)):
        if options.seed is not None:
            lines.append("")
            lines.append("[schedule.options]")
            lines.append(f"seed = {options.seed}")
        return
    if isinstance(options, SwissOptions):
        lines.append("")
        lines.append("[schedule.options]")
        lines.append(f"allowed_repeats = {options.allowed_repeats}")
        if options.seed is not None:
            lines.append(f"seed = {options.seed}")
        return
    if isinstance(options, QuartileOptions):
        if options.block_start_round is not None or options.seed is not None:
            lines.append("")
            lines.append("[schedule.options]")
            if options.block_start_round is not None:
                lines.append(f"block_start_round = {options.block_start_round}")
            if options.seed is not None:
                lines.append(f"seed = {options.seed}")
        return
    if options.values:
        _emit_future_option_table(lines, ("schedule", "options"), options.values)


def emit_plan_toml(plan: TournamentPlan) -> str:
    """Emit deterministic, human-readable TOML for ``plan``."""
    lines: list[str] = [f"plan_version = {plan.plan_version}", "", "[tournament]"]
    lines.append(f"name = {_toml_string(plan.name)}")
    lines.append(f"planned_rounds = {plan.planned_rounds}")
    ruleset_identifier = _toml_string(plan.ruleset.identifier)
    ruleset_version = _toml_string(plan.ruleset.version)
    lines.append(f"ruleset = {{ identifier = {ruleset_identifier}, version = {ruleset_version} }}")
    lines.append(f"default_bye_spread = {plan.default_bye_spread}")
    lines.append(f"default_forfeit_spread = {plan.default_forfeit_spread}")

    for player in plan.players:
        lines.append("")
        lines.append("[[players]]")
        lines.append(f"key = {_toml_string(player.key)}")
        lines.append(f"name = {_toml_string(player.details.name)}")
        if player.details.wespa_id is not None:
            lines.append(f"wespa_id = {_toml_string(player.details.wespa_id)}")
        if player.details.rating is not None:
            lines.append(f"rating = {player.details.rating}")
        if player.details.country is not None:
            lines.append(f"country = {_toml_string(player.details.country)}")

    lines.append("")
    lines.append("[grouping]")
    if isinstance(plan.grouping, RatingGroupingConfig):
        lines.append('mode = "rating"')
        if plan.grouping.group_size is not None:
            lines.append(f"group_size = {plan.grouping.group_size}")
        lines.append("merge_remainder = " + ("true" if plan.grouping.merge_remainder else "false"))
        lines.append(f"name_prefix = {_toml_string(plan.grouping.name_prefix)}")
    else:
        lines.append('mode = "explicit"')
        for division in plan.grouping.divisions:
            lines.append("")
            lines.append("[[grouping.divisions]]")
            lines.append(f"key = {_toml_string(division.key)}")
            lines.append(f"name = {_toml_string(division.name)}")
            lines.append(f"players = {_toml_inline_value(division.players)}")

    for entry in plan.schedule.entries:
        lines.append("")
        lines.append("[[schedule]]")
        division_filter = entry.division_key if entry.division_key is not None else "all"
        lines.append(f"division = {_toml_string(division_filter)}")
        lines.append(f"rounds = {_toml_string(_format_round_selector(entry.rounds))}")
        lines.append(f"strategy = {_toml_string(entry.strategy.identifier)}")
        lines.append(f"strategy_version = {_toml_string(entry.strategy.version)}")
        if entry.as_of_round is not None:
            lines.append(f"as_of_round = {entry.as_of_round}")
        _emit_options(lines, entry.options)

    return "\n".join(lines) + "\n"
