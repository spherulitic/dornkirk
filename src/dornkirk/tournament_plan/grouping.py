"""Deterministic grouping resolution for rating and explicit division modes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from dornkirk.tournament_plan.errors import PlanValidationError
from dornkirk.tournament_plan.models import (
    ExplicitGroupingConfig,
    PlanPlayer,
    PlayerDetails,
    RatingGroupingConfig,
    TournamentPlan,
)


@dataclass(frozen=True, slots=True)
class ResolvedPlayer:
    """A player placed in a resolved division with a display number."""

    key: str
    display_number: int
    details: PlayerDetails

    @property
    def name(self) -> str:
        """The player's display name."""
        return self.details.name


@dataclass(frozen=True, slots=True)
class ResolvedDivision:
    """An ordered resolved division with ordered players and display numbers."""

    key: str
    name: str
    order: int
    players: tuple[ResolvedPlayer, ...]


@dataclass(frozen=True, slots=True)
class ResolvedGrouping:
    """Concrete resolved division layout with key mappings.

    ``divisions`` are in display order (``order`` starts at 1), and players in
    each division are in roster order with division-local display numbers
    starting at 1.
    """

    divisions: tuple[ResolvedDivision, ...]

    @property
    def divisions_by_key(self) -> Mapping[str, ResolvedDivision]:
        """Mapping from division key to resolved division."""
        return MappingProxyType({division.key: division for division in self.divisions})

    @property
    def players_by_key(self) -> Mapping[str, ResolvedPlayer]:
        """Mapping from plan-local player key to resolved player."""
        players: dict[str, ResolvedPlayer] = {}
        for division in self.divisions:
            for player in division.players:
                players[player.key] = player
        return MappingProxyType(players)

    @property
    def division_key_by_player(self) -> Mapping[str, str]:
        """Mapping from plan-local player key to resolved division key."""
        division_keys: dict[str, str] = {}
        for division in self.divisions:
            for player in division.players:
                division_keys[player.key] = division.key
        return MappingProxyType(division_keys)


def _rating_sort_key(player: PlanPlayer) -> tuple[bool, int, str, str]:
    rating = player.details.rating
    return (
        rating is None,
        -(rating if rating is not None else 0),
        player.details.name.casefold(),
        player.key,
    )


def _validate_players(
    players: tuple[PlanPlayer, ...], path: str = "players"
) -> tuple[PlanPlayer, ...]:
    if not isinstance(players, (tuple, list)):
        raise PlanValidationError(path, "players must be a list")
    ordered = tuple(players)
    if not ordered:
        raise PlanValidationError(path, "at least one player is required")
    seen: set[str] = set()
    for index, player in enumerate(ordered):
        if not isinstance(player, PlanPlayer):
            raise PlanValidationError(f"{path}[{index}]", "player must be a PlanPlayer")
        if player.key in seen:
            raise PlanValidationError(
                f"{path}[{index}].key", f"duplicate player key '{player.key}'"
            )
        seen.add(player.key)
    return ordered


def resolve_rating_grouping(
    players: tuple[PlanPlayer, ...], config: RatingGroupingConfig
) -> ResolvedGrouping:
    """Resolve rating-sorted groups with documented remainder handling.

    Players sort by rating descending (missing ratings last), then case-insensitive
    name, then key. When ``group_size`` is omitted or at least the player count,
    all players form one group. Otherwise a short final remainder is merged into
    the preceding group unless ``merge_remainder`` is false.
    """
    validated_players = _validate_players(players)
    ordered = sorted(validated_players, key=_rating_sort_key)
    group_size = config.group_size
    count = len(ordered)

    if group_size is None or group_size >= count:
        sizes = [count]
    else:
        full_groups, remainder = divmod(count, group_size)
        sizes = [group_size] * full_groups
        if remainder:
            if config.merge_remainder:
                sizes[-1] += remainder
            else:
                sizes.append(remainder)

    divisions: list[ResolvedDivision] = []
    offset = 0
    for group_index, size in enumerate(sizes, start=1):
        group_players = ordered[offset : offset + size]
        offset += size
        resolved_players = tuple(
            ResolvedPlayer(
                key=player.key,
                display_number=display_number,
                details=player.details,
            )
            for display_number, player in enumerate(group_players, start=1)
        )
        divisions.append(
            ResolvedDivision(
                key=f"division-{group_index}",
                name=f"{config.name_prefix} {group_index}",
                order=group_index,
                players=resolved_players,
            )
        )
    return ResolvedGrouping(divisions=tuple(divisions))


def resolve_explicit_grouping(
    players: tuple[PlanPlayer, ...], config: ExplicitGroupingConfig
) -> ResolvedGrouping:
    """Resolve explicit divisions while preserving their declaration order.

    Every plan player must appear exactly once across all divisions; each
    division must be non-empty and its players keep the authored order for
    display numbering.
    """
    validated_players = _validate_players(players)
    players_by_key = {player.key: player for player in validated_players}
    assigned: dict[str, str] = {}
    divisions: list[ResolvedDivision] = []
    for division_index, division in enumerate(config.divisions):
        resolved_players: list[ResolvedPlayer] = []
        for player_index, player_key in enumerate(division.players):
            player_path = f"grouping.divisions[{division_index}].players[{player_index}]"
            if player_key not in players_by_key:
                raise PlanValidationError(player_path, f"unknown player key '{player_key}'")
            if player_key in assigned:
                raise PlanValidationError(
                    player_path,
                    f"player '{player_key}' is already assigned to division "
                    f"'{assigned[player_key]}'",
                )
            assigned[player_key] = division.key
            resolved_players.append(
                ResolvedPlayer(
                    key=player_key,
                    display_number=player_index + 1,
                    details=players_by_key[player_key].details,
                )
            )
        divisions.append(
            ResolvedDivision(
                key=division.key,
                name=division.name,
                order=division_index + 1,
                players=tuple(resolved_players),
            )
        )

    missing = sorted(player_key for player_key in players_by_key if player_key not in assigned)
    if missing:
        joined = ", ".join(repr(key) for key in missing)
        raise PlanValidationError(
            "grouping.divisions",
            f"every player must be assigned to exactly one division; unassigned: {joined}",
        )
    return ResolvedGrouping(divisions=tuple(divisions))


def resolve_grouping(plan: TournamentPlan) -> ResolvedGrouping:
    """Resolve a plan's grouping configuration into a concrete division layout."""
    if isinstance(plan.grouping, RatingGroupingConfig):
        return resolve_rating_grouping(plan.players, plan.grouping)
    if isinstance(plan.grouping, ExplicitGroupingConfig):
        return resolve_explicit_grouping(plan.players, plan.grouping)
    raise PlanValidationError("grouping", "unsupported grouping configuration")
