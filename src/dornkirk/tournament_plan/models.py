"""Frozen immutable tournament-plan model types.

The plan model is pure data. It depends only on the Python standard library and
contains no storage, application-service, LLM, or user-interface behavior.
Invariants that require the whole player roster (grouping coverage, schedule
coverage, and manual draw validation) are checked by the deterministic
resolution functions; local field invariants are enforced at construction time.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import ClassVar, Literal, cast

from dornkirk.tournament_plan.errors import PlanValidationError

PLAN_VERSION = 1


def _validation_error(path: str, message: str) -> PlanValidationError:
    return PlanValidationError(path, message)


def _nonempty_str(value: object, path: str, label: str = "value") -> str:
    if not isinstance(value, str):
        raise _validation_error(path, f"{label} must be a string")
    if not value.strip():
        raise _validation_error(path, f"{label} must not be empty")
    return value


def _optional_str(value: object, path: str, label: str = "value") -> str | None:
    if value is None:
        return None
    return _nonempty_str(value, path, label)


def _int_value(value: object, path: str, label: str = "value") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _validation_error(path, f"{label} must be an integer")
    return value


def _positive_int(value: object, path: str, label: str = "value") -> int:
    integer = _int_value(value, path, label)
    if integer <= 0:
        raise _validation_error(path, f"{label} must be a positive integer")
    return integer


def _bool_value(value: object, path: str, label: str = "value") -> bool:
    if not isinstance(value, bool):
        raise _validation_error(path, f"{label} must be a boolean")
    return value


def _non_negative_int(value: object, path: str, label: str = "value") -> int:
    integer = _int_value(value, path, label)
    if integer < 0:
        raise _validation_error(path, f"{label} must be a non-negative integer")
    return integer


def _optional_int(value: object, path: str, label: str = "value") -> int | None:
    if value is None:
        return None
    return _int_value(value, path, label)


@dataclass(frozen=True, slots=True)
class RulesetRef:
    """Ruleset identifier and version governing the planned tournament."""

    identifier: str
    version: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "identifier", _nonempty_str(self.identifier, "ruleset.identifier", "identifier")
        )
        object.__setattr__(
            self, "version", _nonempty_str(self.version, "ruleset.version", "version")
        )


@dataclass(frozen=True, slots=True)
class StrategyRef:
    """Pairing strategy identifier and version."""

    identifier: str
    version: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "identifier", _nonempty_str(self.identifier, "strategy", "strategy identifier")
        )
        object.__setattr__(
            self, "version", _nonempty_str(self.version, "strategy_version", "strategy version")
        )


MANUAL_STRATEGY = StrategyRef("manual", "1")
SEEDED_RANDOM_STRATEGY = StrategyRef("seeded_random", "1")
ROUND_ROBIN_STRATEGY = StrategyRef("round_robin", "1")
KING_OF_THE_HILL_STRATEGY = StrategyRef("king_of_the_hill", "1")
QUEEN_OF_THE_HILL_STRATEGY = StrategyRef("queen_of_the_hill", "1")
SWISS_STRATEGY = StrategyRef("swiss", "1")
QUARTILE_STRATEGY = StrategyRef("quartile", "1")


@dataclass(frozen=True, slots=True)
class PlayerDetails:
    """Player details carried by a plan-local player entry."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _nonempty_str(self.name, "name", "player name"))
        object.__setattr__(self, "wespa_id", _optional_str(self.wespa_id, "wespa_id", "WESPA id"))
        if self.rating is not None:
            rating = _int_value(self.rating, "rating", "rating")
            if rating < 0:
                raise _validation_error("rating", "rating must be a non-negative integer")
        object.__setattr__(self, "country", _optional_str(self.country, "country", "country"))


@dataclass(frozen=True, slots=True)
class PlanPlayer:
    """A player identified by a stable plan-local key."""

    key: str
    details: PlayerDetails

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", _nonempty_str(self.key, "players.key", "player key"))
        if not isinstance(self.details, PlayerDetails):
            raise _validation_error("players.details", "player details must be PlayerDetails")


@dataclass(frozen=True, slots=True)
class RatingGroupingConfig:
    """Rating-sorted grouping configuration.

    Sorting is by rating descending (missing ratings last), then player name
    case-insensitively, then player key. A short final remainder group is
    merged into the previous group unless ``merge_remainder`` is false.
    """

    group_size: int | None = None
    merge_remainder: bool = True
    name_prefix: str = "Division"
    mode: ClassVar[Literal["rating"]] = "rating"

    def __post_init__(self) -> None:
        if self.group_size is not None:
            object.__setattr__(
                self,
                "group_size",
                _positive_int(self.group_size, "grouping.group_size", "group size"),
            )
        object.__setattr__(
            self,
            "merge_remainder",
            _bool_value(self.merge_remainder, "grouping.merge_remainder", "merge_remainder"),
        )
        object.__setattr__(
            self,
            "name_prefix",
            _nonempty_str(self.name_prefix, "grouping.name_prefix", "name prefix"),
        )


@dataclass(frozen=True, slots=True)
class ExplicitDivisionConfig:
    """One named explicit division and its ordered player keys."""

    key: str
    name: str
    players: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "key", _nonempty_str(self.key, "grouping.divisions.key", "division key")
        )
        object.__setattr__(
            self, "name", _nonempty_str(self.name, "grouping.divisions.name", "division name")
        )
        raw_players: object = self.players
        if not isinstance(raw_players, (tuple, list)):
            raise _validation_error("grouping.divisions.players", "players must be a list")
        players = tuple(
            _nonempty_str(item, "grouping.divisions.players", "player key") for item in raw_players
        )
        if not players:
            raise _validation_error(
                "grouping.divisions.players",
                "an explicit division must contain at least one player",
            )
        object.__setattr__(self, "players", players)


@dataclass(frozen=True, slots=True)
class ExplicitGroupingConfig:
    """Explicit named divisions in display order."""

    divisions: tuple[ExplicitDivisionConfig, ...]
    mode: ClassVar[Literal["explicit"]] = "explicit"

    def __post_init__(self) -> None:
        raw_divisions: object = self.divisions
        if not isinstance(raw_divisions, (tuple, list)):
            raise _validation_error("grouping.divisions", "divisions must be a list")
        divisions = tuple(raw_divisions)
        if not divisions:
            raise _validation_error(
                "grouping.divisions", "explicit grouping requires at least one division"
            )
        seen_keys: set[str] = set()
        seen_names: set[str] = set()
        for index, division in enumerate(divisions):
            if not isinstance(division, ExplicitDivisionConfig):
                raise _validation_error(
                    f"grouping.divisions[{index}]", "division must be an ExplicitDivisionConfig"
                )
            if division.key in seen_keys:
                raise _validation_error(
                    f"grouping.divisions[{index}].key",
                    f"duplicate division key '{division.key}'",
                )
            seen_keys.add(division.key)
            folded = division.name.casefold()
            if folded in seen_names:
                raise _validation_error(
                    f"grouping.divisions[{index}].name",
                    f"duplicate division name '{division.name}'",
                )
            seen_names.add(folded)
        object.__setattr__(self, "divisions", divisions)


type GroupingConfig = RatingGroupingConfig | ExplicitGroupingConfig


@dataclass(frozen=True, slots=True)
class ManualBoard:
    """An explicit manual board with an ordered pair and first-player key."""

    players: tuple[str, str]
    first_player: str

    def __post_init__(self) -> None:
        raw_players: object = self.players
        if not isinstance(raw_players, (tuple, list)):
            raise _validation_error("schedule.options.boards.players", "players must be a list")
        if len(raw_players) != 2:
            raise _validation_error(
                "schedule.options.boards.players", "each board must list exactly two players"
            )
        players = (
            _nonempty_str(raw_players[0], "schedule.options.boards.players", "player key"),
            _nonempty_str(raw_players[1], "schedule.options.boards.players", "player key"),
        )
        object.__setattr__(self, "players", players)
        object.__setattr__(
            self,
            "first_player",
            _nonempty_str(
                self.first_player, "schedule.options.boards.first_player", "first-player key"
            ),
        )


@dataclass(frozen=True, slots=True)
class ManualOptions:
    """Manual pairing options: ordered boards and bye player keys."""

    boards: tuple[ManualBoard, ...] = ()
    byes: tuple[str, ...] = ()
    kind: ClassVar[Literal["manual"]] = "manual"

    def __post_init__(self) -> None:
        raw_boards: object = self.boards
        if not isinstance(raw_boards, (tuple, list)):
            raise _validation_error("schedule.options.boards", "boards must be a list")
        boards = tuple(raw_boards)
        for index, board in enumerate(boards):
            if not isinstance(board, ManualBoard):
                raise _validation_error(
                    f"schedule.options.boards[{index}]", "board must be a ManualBoard"
                )
        object.__setattr__(self, "boards", boards)

        raw_byes: object = self.byes
        if not isinstance(raw_byes, (tuple, list)):
            raise _validation_error("schedule.options.byes", "byes must be a list")
        byes = tuple(
            _nonempty_str(item, "schedule.options.byes", "bye player key") for item in raw_byes
        )
        object.__setattr__(self, "byes", tuple(sorted(byes)))


@dataclass(frozen=True, slots=True)
class SeededRandomOptions:
    """Seeded-random pairing options; ``None`` lets execution derive a seed."""

    seed: int | None = None
    kind: ClassVar[Literal["seeded_random"]] = "seeded_random"

    def __post_init__(self) -> None:
        if self.seed is not None:
            object.__setattr__(self, "seed", _int_value(self.seed, "schedule.options.seed", "seed"))


@dataclass(frozen=True, slots=True)
class RoundRobinOptions:
    """Round-robin pairing options (no additional options are supported)."""

    kind: ClassVar[Literal["round_robin"]] = "round_robin"


@dataclass(frozen=True, slots=True)
class KingOfTheHillOptions:
    """King-of-the-Hill options with an optional fixed pairing seed."""

    seed: int | None = None
    kind: ClassVar[Literal["king_of_the_hill"]] = "king_of_the_hill"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "seed",
            _optional_int(self.seed, "schedule.options.seed", "seed"),
        )


@dataclass(frozen=True, slots=True)
class QueenOfTheHillOptions:
    """Queen-of-the-Hill options with an optional fixed pairing seed."""

    seed: int | None = None
    kind: ClassVar[Literal["queen_of_the_hill"]] = "queen_of_the_hill"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "seed",
            _optional_int(self.seed, "schedule.options.seed", "seed"),
        )


@dataclass(frozen=True, slots=True)
class SwissOptions:
    """Swiss pairing options: hard repeat cap and optional fixed seed."""

    allowed_repeats: int = 0
    seed: int | None = None
    kind: ClassVar[Literal["swiss"]] = "swiss"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "allowed_repeats",
            _non_negative_int(
                self.allowed_repeats,
                "schedule.options.allowed_repeats",
                "allowed_repeats",
            ),
        )
        object.__setattr__(
            self,
            "seed",
            _optional_int(self.seed, "schedule.options.seed", "seed"),
        )


@dataclass(frozen=True, slots=True)
class QuartileOptions:
    """Quartile options: optional block start round and fixed pairing seed."""

    block_start_round: int | None = None
    seed: int | None = None
    kind: ClassVar[Literal["quartile"]] = "quartile"

    def __post_init__(self) -> None:
        if self.block_start_round is not None:
            object.__setattr__(
                self,
                "block_start_round",
                _positive_int(
                    self.block_start_round,
                    "schedule.options.block_start_round",
                    "block_start_round",
                ),
            )
        object.__setattr__(
            self,
            "seed",
            _optional_int(self.seed, "schedule.options.seed", "seed"),
        )


type PlanOptionValue = (
    str | int | float | bool | tuple["PlanOptionValue", ...] | Mapping[str, "PlanOptionValue"]
)


def _empty_option_mapping() -> Mapping[str, PlanOptionValue]:
    return MappingProxyType({})


def _freeze_option_value(value: object, path: str) -> PlanOptionValue:
    if isinstance(value, bool):
        return value
    if isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _validation_error(path, "option float values must be finite")
        return value
    if isinstance(value, Mapping):
        return _freeze_option_mapping(cast("Mapping[object, object]", value), path)
    if isinstance(value, (list, tuple)):
        return tuple(
            _freeze_option_value(item, f"{path}[{index}]") for index, item in enumerate(value)
        )
    raise _validation_error(
        path,
        f"unsupported option value type {type(value).__name__}; expected string, integer, "
        "finite float, boolean, array, or table",
    )


def _freeze_option_mapping(
    value: Mapping[object, object], path: str
) -> Mapping[str, PlanOptionValue]:
    if not isinstance(value, Mapping):
        raise _validation_error(path, "options must be a table")
    frozen: dict[str, PlanOptionValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise _validation_error(path, "option table keys must be strings")
        if not key:
            raise _validation_error(path, "option table keys must not be empty")
        frozen[key] = _freeze_option_value(item, f"{path}.{key}")
    return MappingProxyType(dict(sorted(frozen.items())))


@dataclass(frozen=True, slots=True)
class FutureStrategyOptions:
    """Extensible opaque options for future pairing strategies.

    The mapping accepts TOML/JSON-compatible values only (string, integer,
    finite float, boolean, array, or table). No future strategy is implemented
    here; preserving this structure keeps schedules forward-compatible.
    """

    values: Mapping[str, PlanOptionValue] = field(default_factory=_empty_option_mapping)
    kind: ClassVar[Literal["future"]] = "future"

    def __post_init__(self) -> None:
        if not isinstance(self.values, Mapping):
            raise _validation_error("schedule.options", "options must be a table")
        object.__setattr__(
            self,
            "values",
            _freeze_option_mapping(
                cast("Mapping[object, object]", self.values), "schedule.options"
            ),
        )

    def __hash__(self) -> int:
        return hash(_option_value_sort_key(self.values))


type StrategyOptions = (
    ManualOptions
    | SeededRandomOptions
    | RoundRobinOptions
    | KingOfTheHillOptions
    | QueenOfTheHillOptions
    | SwissOptions
    | QuartileOptions
    | FutureStrategyOptions
)


@dataclass(frozen=True, slots=True)
class RoundRange:
    """Inclusive positive round-number range."""

    start: int
    end: int

    def __post_init__(self) -> None:
        start = _positive_int(self.start, "rounds", "range start")
        end = _positive_int(self.end, "rounds", "range end")
        if start > end:
            raise _validation_error("rounds", f"round range start {start} exceeds end {end}")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True, slots=True)
class RoundSelector:
    """Canonical round selector: either all rounds or merged inclusive ranges."""

    all_rounds: bool = False
    ranges: tuple[RoundRange, ...] = ()

    def __post_init__(self) -> None:
        all_rounds = _bool_value(self.all_rounds, "rounds", "all_rounds")
        raw_ranges: object = self.ranges
        if not isinstance(raw_ranges, (tuple, list)):
            raise _validation_error("rounds", "ranges must be a list")
        ranges = tuple(raw_ranges)
        for index, round_range in enumerate(ranges):
            if not isinstance(round_range, RoundRange):
                raise _validation_error(f"rounds[{index}]", "range must be a RoundRange")
        if all_rounds:
            if ranges:
                raise _validation_error(
                    "rounds", "an all-rounds selector cannot also specify ranges"
                )
            object.__setattr__(self, "all_rounds", True)
            object.__setattr__(self, "ranges", ())
            return
        if not ranges:
            raise _validation_error("rounds", "round selector must not be empty")
        ordered = sorted(ranges, key=lambda item: (item.start, item.end))
        merged: list[RoundRange] = []
        for round_range in ordered:
            if not merged:
                merged.append(round_range)
                continue
            previous = merged[-1]
            if round_range.start <= previous.end:
                raise _validation_error(
                    "rounds",
                    f"round ranges overlap at round {round_range.start}",
                )
            if round_range.start == previous.end + 1:
                merged[-1] = RoundRange(previous.start, round_range.end)
            else:
                merged.append(round_range)
        object.__setattr__(self, "all_rounds", False)
        object.__setattr__(self, "ranges", tuple(merged))

    @classmethod
    def every_round(cls) -> RoundSelector:
        """Select every planned round."""
        return cls(all_rounds=True)

    def resolve(self, planned_rounds: int, path: str = "rounds") -> tuple[int, ...]:
        """Return selected round numbers in ascending order, validating bounds."""
        planned = _positive_int(planned_rounds, "planned_rounds", "planned rounds")
        if self.all_rounds:
            return tuple(range(1, planned + 1))
        rounds: list[int] = []
        for round_range in self.ranges:
            if round_range.end > planned:
                raise _validation_error(
                    path,
                    f"round {round_range.end} exceeds planned_rounds {planned}",
                )
            rounds.extend(range(round_range.start, round_range.end + 1))
        return tuple(rounds)


@dataclass(frozen=True, slots=True)
class ScheduleEntry:
    """A default pairing policy for a division filter and round selector.

    ``division_key`` is ``None`` for all divisions or a named division key.
    ``strategy`` must match the options type: known manual, seeded-random,
    round-robin, ranking, and Quartile strategies require their typed options,
    while an unknown strategy identifier carries ``FutureStrategyOptions``
    unchanged. ``as_of_round`` optionally selects an explicit standings snapshot
    for every round covered by the entry.
    """

    division_key: str | None
    rounds: RoundSelector
    strategy: StrategyRef
    options: StrategyOptions

    as_of_round: int | None = None

    def __post_init__(self) -> None:
        if self.division_key is not None:
            object.__setattr__(
                self,
                "division_key",
                _nonempty_str(self.division_key, "schedule.division", "division key"),
            )
        if not isinstance(self.rounds, RoundSelector):
            raise _validation_error("schedule.rounds", "rounds must be a RoundSelector")
        if not isinstance(self.strategy, StrategyRef):
            raise _validation_error("schedule.strategy", "strategy must be a StrategyRef")
        if self.as_of_round is not None:
            object.__setattr__(
                self,
                "as_of_round",
                _non_negative_int(
                    self.as_of_round,
                    "schedule.as_of_round",
                    "as_of_round",
                ),
            )

        identifier = self.strategy.identifier
        version = self.strategy.version
        expected_options_type: type[object] | None = {
            "manual": ManualOptions,
            "seeded_random": SeededRandomOptions,
            "round_robin": RoundRobinOptions,
            "king_of_the_hill": KingOfTheHillOptions,
            "queen_of_the_hill": QueenOfTheHillOptions,
            "swiss": SwissOptions,
            "quartile": QuartileOptions,
        }.get(identifier)
        if expected_options_type is not None:
            if version != "1":
                raise _validation_error(
                    "schedule.strategy_version",
                    f"unsupported version '{version}' for strategy '{identifier}'; supported: 1",
                )
            if not isinstance(self.options, expected_options_type):
                raise _validation_error(
                    "schedule.options",
                    f"{identifier} strategy requires {expected_options_type.__name__}",
                )
        elif not isinstance(self.options, FutureStrategyOptions):
            raise _validation_error(
                "schedule.options",
                f"unknown strategy '{identifier}' requires FutureStrategyOptions",
            )


def _option_sort_key(options: StrategyOptions) -> tuple[object, ...]:
    if isinstance(options, ManualOptions):
        return (
            "manual",
            tuple((board.players, board.first_player) for board in options.boards),
            options.byes,
        )
    if isinstance(options, SeededRandomOptions):
        return (
            "seeded_random",
            options.seed is not None,
            options.seed if options.seed is not None else 0,
        )
    if isinstance(options, RoundRobinOptions):
        return ("round_robin",)
    if isinstance(options, KingOfTheHillOptions):
        return (
            "king_of_the_hill",
            options.seed is not None,
            options.seed if options.seed is not None else 0,
        )
    if isinstance(options, QueenOfTheHillOptions):
        return (
            "queen_of_the_hill",
            options.seed is not None,
            options.seed if options.seed is not None else 0,
        )
    if isinstance(options, SwissOptions):
        return (
            "swiss",
            options.allowed_repeats,
            options.seed is not None,
            options.seed if options.seed is not None else 0,
        )
    if isinstance(options, QuartileOptions):
        return (
            "quartile",
            options.block_start_round is not None,
            options.block_start_round if options.block_start_round is not None else 0,
            options.seed is not None,
            options.seed if options.seed is not None else 0,
        )
    return ("future", _option_value_sort_key(options.values))


def _option_value_sort_key(value: PlanOptionValue) -> tuple[object, ...]:
    if isinstance(value, Mapping):
        return (
            "mapping",
            tuple((key, _option_value_sort_key(item)) for key, item in sorted(value.items())),
        )
    if isinstance(value, tuple):
        return ("array", tuple(_option_value_sort_key(item) for item in value))
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", value)
    return ("str", value)


def _schedule_entry_sort_key(entry: ScheduleEntry) -> tuple[object, ...]:
    return (
        entry.division_key is not None,
        entry.division_key or "",
        entry.rounds.all_rounds,
        tuple((item.start, item.end) for item in entry.rounds.ranges),
        entry.strategy.identifier,
        entry.strategy.version,
        entry.as_of_round is not None,
        entry.as_of_round if entry.as_of_round is not None else 0,
        _option_sort_key(entry.options),
    )


@dataclass(frozen=True, slots=True)
class ScheduleConfig:
    """Ordered collection of schedule defaults, canonicalized by entry key."""

    entries: tuple[ScheduleEntry, ...] = ()

    def __post_init__(self) -> None:
        raw_entries: object = self.entries
        if not isinstance(raw_entries, (tuple, list)):
            raise _validation_error("schedule", "schedule must be a list of entries")
        entries = tuple(raw_entries)
        for index, entry in enumerate(entries):
            if not isinstance(entry, ScheduleEntry):
                raise _validation_error(
                    f"schedule[{index}]", "schedule entry must be a ScheduleEntry"
                )
        object.__setattr__(self, "entries", tuple(sorted(entries, key=_schedule_entry_sort_key)))


@dataclass(frozen=True, slots=True)
class TournamentPlan:
    """Immutable, versioned tournament plan independent of simulation results.

    Players are canonicalized by plan-local key. Defaults are documented:
    ``plan_version`` is 1, ``default_bye_spread`` is 100,
    ``default_forfeit_spread`` is -100, and optional tournament fields default
    to those values or ``None``.
    """

    name: str
    planned_rounds: int
    ruleset: RulesetRef
    players: tuple[PlanPlayer, ...]
    grouping: GroupingConfig
    schedule: ScheduleConfig
    plan_version: int = PLAN_VERSION
    default_bye_spread: int = 100
    default_forfeit_spread: int = -100

    def __post_init__(self) -> None:
        plan_version = _int_value(self.plan_version, "plan_version", "plan version")
        if plan_version != PLAN_VERSION:
            raise _validation_error(
                "plan_version",
                f"unsupported plan version {plan_version}; only version {PLAN_VERSION} "
                "is supported",
            )
        object.__setattr__(self, "plan_version", plan_version)
        object.__setattr__(
            self, "name", _nonempty_str(self.name, "tournament.name", "tournament name")
        )
        object.__setattr__(
            self,
            "planned_rounds",
            _positive_int(self.planned_rounds, "tournament.planned_rounds", "planned rounds"),
        )
        if not isinstance(self.ruleset, RulesetRef):
            raise _validation_error("tournament.ruleset", "ruleset must be a RulesetRef")
        object.__setattr__(
            self,
            "default_bye_spread",
            _int_value(
                self.default_bye_spread, "tournament.default_bye_spread", "default bye spread"
            ),
        )
        object.__setattr__(
            self,
            "default_forfeit_spread",
            _int_value(
                self.default_forfeit_spread,
                "tournament.default_forfeit_spread",
                "default forfeit spread",
            ),
        )

        raw_players: object = self.players
        if not isinstance(raw_players, (tuple, list)):
            raise _validation_error("players", "players must be a list")
        players = tuple(raw_players)
        if not players:
            raise _validation_error("players", "at least one player is required")
        seen_keys: set[str] = set()
        seen_wespa_ids: set[str] = set()
        for index, player in enumerate(players):
            if not isinstance(player, PlanPlayer):
                raise _validation_error(f"players[{index}]", "player must be a PlanPlayer")
            if player.key in seen_keys:
                raise _validation_error(
                    f"players[{index}].key", f"duplicate player key '{player.key}'"
                )
            seen_keys.add(player.key)
            wespa_id = player.details.wespa_id
            if wespa_id is not None:
                if wespa_id in seen_wespa_ids:
                    raise _validation_error(
                        f"players[{index}].wespa_id",
                        f"duplicate WESPA id '{wespa_id}'",
                    )
                seen_wespa_ids.add(wespa_id)
        object.__setattr__(self, "players", tuple(sorted(players, key=lambda item: item.key)))

        if not isinstance(self.grouping, (RatingGroupingConfig, ExplicitGroupingConfig)):
            raise _validation_error(
                "grouping", "grouping must be a RatingGroupingConfig or ExplicitGroupingConfig"
            )
        if not isinstance(self.schedule, ScheduleConfig):
            raise _validation_error("schedule", "schedule must be a ScheduleConfig")
