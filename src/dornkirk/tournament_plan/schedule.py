"""Deterministic pairing-schedule resolution and resolved-plan layout."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from dornkirk.tournament_plan.errors import PlanValidationError
from dornkirk.tournament_plan.grouping import (
    ResolvedDivision,
    ResolvedGrouping,
    ResolvedPlayer,
    resolve_grouping,
)
from dornkirk.tournament_plan.models import (
    MANUAL_STRATEGY,
    ManualOptions,
    QuartileOptions,
    StrategyOptions,
    StrategyRef,
    TournamentPlan,
)


@dataclass(frozen=True, slots=True)
class ResolvedRoundPolicy:
    """The resolved default pairing policy for one division and round."""

    round_number: int
    strategy: StrategyRef
    options: StrategyOptions
    as_of_round: int | None = None


@dataclass(frozen=True, slots=True)
class ResolvedDivisionSchedule:
    """Resolved policies for every planned round of one division."""

    division_key: str
    rounds: tuple[ResolvedRoundPolicy, ...]

    def policy_for(self, round_number: int) -> ResolvedRoundPolicy:
        """Return the policy for a one-based planned round number."""
        for policy in self.rounds:
            if policy.round_number == round_number:
                return policy
        raise PlanValidationError(
            "schedule", f"round {round_number} is not planned for division '{self.division_key}'"
        )


@dataclass(frozen=True, slots=True)
class ResolvedPlan:
    """Concrete resolved tournament layout ready for later preparation.

    Contains the original plan, resolved ordered divisions/players with display
    numbers and key mappings, and a complete per-division/per-round schedule.
    """

    plan: TournamentPlan
    grouping: ResolvedGrouping
    schedule: tuple[ResolvedDivisionSchedule, ...]

    @property
    def divisions(self) -> tuple[ResolvedDivision, ...]:
        """Resolved divisions in display order."""
        return self.grouping.divisions

    @property
    def divisions_by_key(self) -> Mapping[str, ResolvedDivision]:
        """Mapping from division key to resolved division."""
        return self.grouping.divisions_by_key

    @property
    def players_by_key(self) -> Mapping[str, ResolvedPlayer]:
        """Mapping from plan-local player key to resolved player."""
        return self.grouping.players_by_key

    @property
    def division_key_by_player(self) -> Mapping[str, str]:
        """Mapping from plan-local player key to resolved division key."""
        return self.grouping.division_key_by_player

    @property
    def schedule_by_division(self) -> Mapping[str, ResolvedDivisionSchedule]:
        """Mapping from division key to its complete resolved schedule."""
        return MappingProxyType({item.division_key: item for item in self.schedule})

    def policy_for(self, division_key: str, round_number: int) -> ResolvedRoundPolicy:
        """Return the default strategy and options for a division/round cell."""
        schedule = self.schedule_by_division.get(division_key)
        if schedule is None:
            raise PlanValidationError("schedule", f"unknown resolved division key '{division_key}'")
        return schedule.policy_for(round_number)


def _validate_manual_for_division(
    options: ManualOptions,
    division: ResolvedDivision,
    *,
    entry_path: str,
) -> None:
    roster = tuple(player.key for player in division.players)
    roster_keys = set(roster)
    used: dict[str, str] = {}

    for board_index, board in enumerate(options.boards):
        board_path = f"{entry_path}.options.boards[{board_index}]"
        player_1, player_2 = board.players
        if player_1 == player_2:
            raise PlanValidationError(
                f"{board_path}.players",
                f"player '{player_1}' cannot be paired with themselves",
            )
        for player_key in board.players:
            if player_key not in roster_keys:
                raise PlanValidationError(
                    f"{board_path}.players",
                    f"player '{player_key}' is not in division '{division.key}'",
                )
            if player_key in used:
                raise PlanValidationError(
                    f"{board_path}.players",
                    f"player '{player_key}' appears more than once in the manual draw",
                )
            used[player_key] = f"board {board_index + 1}"
        if board.first_player not in board.players:
            raise PlanValidationError(
                f"{board_path}.first_player",
                f"first player '{board.first_player}' must be one of "
                f"{board.players[0]!r}, {board.players[1]!r}",
            )

    for bye_index, player_key in enumerate(options.byes):
        bye_path = f"{entry_path}.options.byes[{bye_index}]"
        if player_key not in roster_keys:
            raise PlanValidationError(
                bye_path, f"bye player '{player_key}' is not in division '{division.key}'"
            )
        if player_key in used:
            raise PlanValidationError(
                bye_path,
                f"player '{player_key}' appears more than once in the manual draw",
            )
        used[player_key] = f"bye {bye_index + 1}"

    missing = tuple(key for key in roster if key not in used)
    if missing:
        joined = ", ".join(repr(key) for key in missing)
        raise PlanValidationError(
            f"{entry_path}.options",
            f"manual draw for division '{division.key}' must cover every player exactly once; "
            f"missing: {joined}",
        )
    expected_byes = len(roster) % 2
    if len(options.byes) != expected_byes:
        raise PlanValidationError(
            f"{entry_path}.options.byes",
            f"division '{division.key}' has {len(roster)} players and requires exactly "
            f"{expected_byes} bye(s), got {len(options.byes)}",
        )


def resolve_schedule(
    plan: TournamentPlan, grouping: ResolvedGrouping
) -> tuple[ResolvedDivisionSchedule, ...]:
    """Resolve schedule entries into complete per-division/per-round defaults.

    Entries expand over their round selector for all divisions or the named
    division. Overlapping cells, unknown divisions, out-of-range or invalid
    selectors, uncovered division/round cells, and invalid manual draws are
    rejected with actionable plan errors.
    """
    divisions_by_key = grouping.divisions_by_key
    division_keys = tuple(division.key for division in grouping.divisions)
    policies: dict[tuple[str, int], tuple[int, StrategyRef, StrategyOptions, int | None]] = {}

    for entry_index, entry in enumerate(plan.schedule.entries):
        entry_path = f"schedule[{entry_index}]"
        if entry.division_key is None:
            target_keys = division_keys
        else:
            if entry.division_key not in divisions_by_key:
                raise PlanValidationError(
                    f"{entry_path}.division",
                    f"unknown division key '{entry.division_key}'",
                )
            target_keys = (entry.division_key,)
        selected_rounds = entry.rounds.resolve(plan.planned_rounds, path=f"{entry_path}.rounds")
        if entry.as_of_round is not None:
            for round_number in selected_rounds:
                if entry.as_of_round >= round_number:
                    raise PlanValidationError(
                        f"{entry_path}.as_of_round",
                        f"as_of_round {entry.as_of_round} must be less than round {round_number}",
                    )
        if isinstance(entry.options, QuartileOptions) and (
            entry.options.block_start_round is not None
        ):
            block_start = entry.options.block_start_round
            for round_number in selected_rounds:
                if round_number < block_start or round_number > block_start + 2:
                    raise PlanValidationError(
                        f"{entry_path}.options.block_start_round",
                        f"round {round_number} is outside the Quartile three-round block "
                        f"starting at round {block_start} (rounds {block_start}, "
                        f"{block_start + 1}, {block_start + 2})",
                    )
        for division_key in target_keys:
            division = divisions_by_key[division_key]
            if isinstance(entry.options, ManualOptions) and entry.strategy == MANUAL_STRATEGY:
                _validate_manual_for_division(entry.options, division, entry_path=entry_path)
            for round_number in selected_rounds:
                cell = (division_key, round_number)
                if cell in policies:
                    previous_entry = policies[cell][0]
                    raise PlanValidationError(
                        f"{entry_path}.rounds",
                        f"schedule entry overlaps division '{division_key}' round "
                        f"{round_number} already covered by schedule[{previous_entry}]",
                    )
                policies[cell] = (
                    entry_index,
                    entry.strategy,
                    entry.options,
                    entry.as_of_round,
                )

    gaps: list[tuple[str, int]] = [
        (division_key, round_number)
        for division_key in division_keys
        for round_number in range(1, plan.planned_rounds + 1)
        if (division_key, round_number) not in policies
    ]
    if gaps:
        first_division, first_round = gaps[0]
        preview = ", ".join(f"{key}:round {number}" for key, number in gaps[:5])
        suffix = "" if len(gaps) <= 5 else f" (and {len(gaps) - 5} more)"
        raise PlanValidationError(
            "schedule",
            f"schedule does not cover every division and planned round; first gap is "
            f"division '{first_division}' round {first_round}; missing: {preview}{suffix}",
        )

    resolved: list[ResolvedDivisionSchedule] = []
    for division_key in division_keys:
        round_policies: list[ResolvedRoundPolicy] = []
        for round_number in range(1, plan.planned_rounds + 1):
            _, strategy, options, as_of_round = policies[(division_key, round_number)]
            round_policies.append(
                ResolvedRoundPolicy(
                    round_number=round_number,
                    strategy=strategy,
                    options=options,
                    as_of_round=as_of_round,
                )
            )
        resolved.append(
            ResolvedDivisionSchedule(
                division_key=division_key,
                rounds=tuple(round_policies),
            )
        )
    return tuple(resolved)


def resolve_plan(plan: TournamentPlan) -> ResolvedPlan:
    """Resolve grouping and schedule for ``plan`` into a concrete layout.

    The function is pure and deterministic; repeated calls for the same plan
    produce equal resolved results.
    """
    grouping = resolve_grouping(plan)
    schedule = resolve_schedule(plan, grouping)
    return ResolvedPlan(plan=plan, grouping=grouping, schedule=schedule)
