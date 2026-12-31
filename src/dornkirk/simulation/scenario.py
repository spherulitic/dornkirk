"""Versioned, test-only simulation scenario model and TOML/JSON parsing.

A simulation scenario is deliberately separate from a tournament plan: it has
no tournament setup, player, grouping, or schedule fields. It only carries the
explicit master seed, dummy-result options, and optional scripted result
overrides. Scenarios are never persisted in real tournament state.

Documented TOML/JSON shape (version 1):

- ``scenario_version = 1`` is required at the top level.
- ``master_seed`` is a required integer (booleans are rejected).
- ``[dummy_results]`` is optional with one optional key:
  ``rating_influence`` (finite number in ``[0.0, 1.0]``, default ``0.0``).
- ``[[scripted_results]]`` is an optional array of tables with required fields
  ``division`` (non-empty division key string), ``round`` (positive integer),
  ``board`` (positive integer), ``score_1`` and ``score_2`` (integers, including
  zero, negative, and large values), and optional ``players = [key1, key2]``
  (two distinct non-empty plan-local player keys). Scores always align with the
  board's stored player order when ``players`` is omitted. When ``players`` is
  provided, the target board must contain exactly those two players and
  ``score_1``/``score_2`` align with ``players[0]``/``players[1]``.
- Scripted result targets (division, round, board) must be unique, and two
  scripted results may not target the same player pair within a division round.
- Unknown fields at every level and duplicate JSON object keys are rejected.
"""

from __future__ import annotations

import json
import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dornkirk.simulation.errors import ScenarioParseError, ScenarioValidationError

SCENARIO_VERSION = 1

_TOP_LEVEL_FIELDS = frozenset(
    {"scenario_version", "master_seed", "dummy_results", "scripted_results"}
)
_DUMMY_FIELDS = frozenset({"rating_influence"})
_SCRIPTED_FIELDS = frozenset({"division", "round", "board", "score_1", "score_2", "players"})


def _join(path: str, field_name: str) -> str:
    return field_name if not path else f"{path}.{field_name}"


def _table(value: object, path: str) -> Mapping[object, object]:
    if not isinstance(value, Mapping):
        raise ScenarioValidationError(path, "must be a table")
    return value


def _array(value: object, path: str) -> list[object]:
    if not isinstance(value, (list, tuple)):
        raise ScenarioValidationError(path, "must be an array")
    return list(value)


def _required(table: Mapping[object, object], field_name: str, path: str) -> object:
    if field_name not in table:
        raise ScenarioValidationError(
            _join(path, field_name), f"missing required field '{field_name}'"
        )
    return table[field_name]


def _check_fields(table: Mapping[object, object], allowed: frozenset[str], path: str) -> None:
    for key in table:
        if not isinstance(key, str):
            raise ScenarioValidationError(path, "table keys must be strings")
        if key not in allowed:
            raise ScenarioValidationError(_join(path, key), f"unknown field '{key}'")


def _string(value: object, path: str, label: str = "value") -> str:
    if not isinstance(value, str):
        raise ScenarioValidationError(path, f"{label} must be a string")
    if not value.strip():
        raise ScenarioValidationError(path, f"{label} must not be empty")
    return value


def _integer(value: object, path: str, label: str = "value") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScenarioValidationError(path, f"{label} must be an integer")
    return value


def _positive_integer(value: object, path: str, label: str = "value") -> int:
    integer = _integer(value, path, label)
    if integer <= 0:
        raise ScenarioValidationError(path, f"{label} must be a positive integer")
    return integer


def _number(value: object, path: str, label: str = "value") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScenarioValidationError(path, f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ScenarioValidationError(path, f"{label} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class DummyResultOptions:
    """Options controlling deterministic dummy result generation."""

    rating_influence: float = 0.0

    def __post_init__(self) -> None:
        value = _number(self.rating_influence, "dummy_results.rating_influence", "rating influence")
        if value < 0.0 or value > 1.0:
            raise ScenarioValidationError(
                "dummy_results.rating_influence",
                "rating influence must be between 0.0 and 1.0",
            )
        object.__setattr__(self, "rating_influence", value)


@dataclass(frozen=True, slots=True)
class ScriptedResult:
    """One scripted game result override aligned with a board target."""

    division_key: str
    round_number: int
    board_number: int
    score_1: int
    score_2: int
    players: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "division_key",
            _string(self.division_key, "scripted_results.division", "division key"),
        )
        object.__setattr__(
            self,
            "round_number",
            _positive_integer(self.round_number, "scripted_results.round", "round number"),
        )
        object.__setattr__(
            self,
            "board_number",
            _positive_integer(self.board_number, "scripted_results.board", "board number"),
        )
        object.__setattr__(
            self,
            "score_1",
            _integer(self.score_1, "scripted_results.score_1", "score_1"),
        )
        object.__setattr__(
            self,
            "score_2",
            _integer(self.score_2, "scripted_results.score_2", "score_2"),
        )
        if self.players is not None:
            raw_players: object = self.players
            if not isinstance(raw_players, (tuple, list)) or len(raw_players) != 2:
                raise ScenarioValidationError(
                    "scripted_results.players", "players must list exactly two player keys"
                )
            first = _string(raw_players[0], "scripted_results.players[0]", "player key")
            second = _string(raw_players[1], "scripted_results.players[1]", "player key")
            if first == second:
                raise ScenarioValidationError(
                    "scripted_results.players",
                    "players must be two distinct plan-local player keys",
                )
            object.__setattr__(self, "players", (first, second))

    @property
    def target(
        self,
    ) -> tuple[str, int, int]:
        """Return the primary ``(division_key, round_number, board_number)`` target."""

        return (self.division_key, self.round_number, self.board_number)


def _empty_dummy_options() -> DummyResultOptions:
    return DummyResultOptions()


@dataclass(frozen=True, slots=True)
class SimulationScenario:
    """Validated test-only simulation scenario independent of tournament plans."""

    master_seed: int
    dummy_results: DummyResultOptions = field(default_factory=_empty_dummy_options)
    scripted_results: tuple[ScriptedResult, ...] = ()
    scenario_version: int = SCENARIO_VERSION

    def __post_init__(self) -> None:
        version = _integer(self.scenario_version, "scenario_version", "scenario version")
        if version != SCENARIO_VERSION:
            raise ScenarioValidationError(
                "scenario_version",
                f"unsupported scenario version {version}; only version {SCENARIO_VERSION} "
                "is supported",
            )
        object.__setattr__(self, "scenario_version", version)
        object.__setattr__(
            self,
            "master_seed",
            _integer(self.master_seed, "master_seed", "master seed"),
        )
        if not isinstance(self.dummy_results, DummyResultOptions):
            raise ScenarioValidationError(
                "dummy_results", "dummy results options must be DummyResultOptions"
            )
        raw_scripted: object = self.scripted_results
        if not isinstance(raw_scripted, (tuple, list)):
            raise ScenarioValidationError("scripted_results", "scripted results must be an array")
        scripted = tuple(raw_scripted)
        for index, item in enumerate(scripted):
            if not isinstance(item, ScriptedResult):
                raise ScenarioValidationError(
                    f"scripted_results[{index}]", "scripted result must be a ScriptedResult"
                )
        seen_targets: dict[tuple[str, int, int], int] = {}
        seen_pairs: dict[tuple[str, int, frozenset[str]], int] = {}
        for index, item in enumerate(scripted):
            target = item.target
            if target in seen_targets:
                raise ScenarioValidationError(
                    f"scripted_results[{index}]",
                    "duplicate scripted target for division "
                    f"{item.division_key!r} round {item.round_number} board "
                    f"{item.board_number} (first at scripted_results[{seen_targets[target]}])",
                )
            seen_targets[target] = index
            if item.players is not None:
                pair_key = (
                    item.division_key,
                    item.round_number,
                    frozenset(item.players),
                )
                if pair_key in seen_pairs:
                    raise ScenarioValidationError(
                        f"scripted_results[{index}].players",
                        "duplicate scripted player-pair target in division "
                        f"{item.division_key!r} round {item.round_number} "
                        f"(first at scripted_results[{seen_pairs[pair_key]}])",
                    )
                seen_pairs[pair_key] = index
        object.__setattr__(
            self,
            "scripted_results",
            tuple(sorted(scripted, key=lambda item: item.target)),
        )

    def scripted_for(
        self, division_key: str, round_number: int, board_number: int
    ) -> ScriptedResult | None:
        """Return the scripted override for a targeted board, if any."""

        target = (division_key, round_number, board_number)
        for item in self.scripted_results:
            if item.target == target:
                return item
        return None


def _parse_dummy_results(value: object) -> DummyResultOptions:
    path = "dummy_results"
    table = _table(value, path)
    _check_fields(table, _DUMMY_FIELDS, path)
    rating_influence = _number(
        table.get("rating_influence", 0.0),
        "dummy_results.rating_influence",
        "rating influence",
    )
    return DummyResultOptions(rating_influence=rating_influence)


def _parse_scripted_result(value: object, path: str) -> ScriptedResult:
    table = _table(value, path)
    _check_fields(table, _SCRIPTED_FIELDS, path)
    division_key = _string(_required(table, "division", path), f"{path}.division", "division key")
    round_number = _positive_integer(_required(table, "round", path), f"{path}.round", "round")
    board_number = _positive_integer(_required(table, "board", path), f"{path}.board", "board")
    score_1 = _integer(_required(table, "score_1", path), f"{path}.score_1", "score_1")
    score_2 = _integer(_required(table, "score_2", path), f"{path}.score_2", "score_2")
    players_value = table.get("players")
    players: tuple[str, str] | None = None
    if players_value is not None:
        raw_players = _array(players_value, f"{path}.players")
        if len(raw_players) != 2:
            raise ScenarioValidationError(
                f"{path}.players", "players must list exactly two player keys"
            )
        first = _string(raw_players[0], f"{path}.players[0]", "player key")
        second = _string(raw_players[1], f"{path}.players[1]", "player key")
        if first == second:
            raise ScenarioValidationError(
                f"{path}.players", "players must be two distinct plan-local player keys"
            )
        players = (first, second)
    return ScriptedResult(
        division_key=division_key,
        round_number=round_number,
        board_number=board_number,
        score_1=score_1,
        score_2=score_2,
        players=players,
    )


def _scenario_from_mapping(document: object) -> SimulationScenario:
    root = _table(document, "<scenario>")
    _check_fields(root, _TOP_LEVEL_FIELDS, "")
    version = _integer(
        _required(root, "scenario_version", ""), "scenario_version", "scenario version"
    )
    if version != SCENARIO_VERSION:
        raise ScenarioValidationError(
            "scenario_version",
            f"unsupported scenario version {version}; only version {SCENARIO_VERSION} is supported",
        )
    master_seed = _integer(_required(root, "master_seed", ""), "master_seed", "master seed")
    dummy_raw = root.get("dummy_results")
    dummy_results = DummyResultOptions() if dummy_raw is None else _parse_dummy_results(dummy_raw)
    scripted_raw = root.get("scripted_results", [])
    raw_scripted = _array(scripted_raw, "scripted_results")
    scripted_results = tuple(
        _parse_scripted_result(item, f"scripted_results[{index}]")
        for index, item in enumerate(raw_scripted)
    )
    return SimulationScenario(
        master_seed=master_seed,
        dummy_results=dummy_results,
        scripted_results=scripted_results,
        scenario_version=version,
    )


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
    raise ScenarioParseError("<json>", f"non-finite JSON number '{value}' is not allowed")


def parse_scenario_toml(text: str) -> SimulationScenario:
    """Parse and validate a simulation scenario from TOML text."""

    if not isinstance(text, str):
        raise ScenarioParseError("<toml>", "TOML scenario text must be a string")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ScenarioParseError("<toml>", f"invalid TOML: {exc}") from exc
    return _scenario_from_mapping(document)


def load_scenario_toml(path: str | Path) -> SimulationScenario:
    """Read and parse a TOML simulation scenario from ``path``."""

    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ScenarioParseError(str(file_path), f"cannot read TOML scenario: {exc}") from exc
    return parse_scenario_toml(text)


def parse_scenario_json(text: str) -> SimulationScenario:
    """Parse and validate a simulation scenario from JSON text."""

    if not isinstance(text, str):
        raise ScenarioParseError("<json>", "JSON scenario text must be a string")
    try:
        document = json.loads(
            text,
            object_pairs_hook=_json_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except _DuplicateJsonKey as exc:
        raise ScenarioParseError("<json>", f"duplicate JSON object key '{exc.key}'") from exc
    except json.JSONDecodeError as exc:
        raise ScenarioParseError(
            "<json>",
            f"invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}",
        ) from exc
    return _scenario_from_mapping(document)
