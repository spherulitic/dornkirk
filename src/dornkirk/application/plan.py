"""Pure plan preparation and effective-plan derivation for the application layer.

This module bridges the pure ``tournament_plan`` model and the domain aggregate:
it turns a resolved plan into prepared tournament state, derives an effective
current plan view from authoritative tournament state plus stored schedule
policies, and exports a complete effective plan as deterministic TOML.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from dornkirk.application.errors import (
    TournamentPlanDerivationError,
    TournamentPlanExportError,
)
from dornkirk.application.protocols import IdGenerator
from dornkirk.domain import (
    Division,
    DivisionId,
    DivisionPairingSchedule,
    Player,
    PlayerId,
    PreparedPlan,
    RoundPairingPolicy,
    Tournament,
)
from dornkirk.domain import PlayerDetails as DomainPlayerDetails
from dornkirk.domain import RulesetRef as DomainRulesetRef
from dornkirk.tournament_plan import (
    PLAN_VERSION,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    PlanOptionValue,
    PlanPlayer,
    PlanValidationError,
    QuartileOptions,
    QueenOfTheHillOptions,
    ResolvedPlan,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyOptions,
    SwissOptions,
    TournamentPlan,
    emit_plan_toml,
    resolve_plan,
    serialize_plan_json,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef
from dornkirk.tournament_plan import StrategyRef as PlanStrategyRef


@dataclass(frozen=True, slots=True)
class EffectivePlanPlayer:
    """Current roster player with its preserved or fallback plan-local key."""

    key: str
    player_id: PlayerId
    display_number: int
    details: PlanPlayerDetails


@dataclass(frozen=True, slots=True)
class EffectivePlanDivision:
    """Current division in display order with effective plan-local keys."""

    division_id: DivisionId
    key: str
    name: str
    order: int
    players: tuple[EffectivePlanPlayer, ...]


@dataclass(frozen=True, slots=True)
class MissingScheduleEntry:
    """A current division/planned-round cell without a stored schedule default."""

    division_id: DivisionId
    division_key: str
    division_name: str
    round_number: int


@dataclass(frozen=True, slots=True)
class TournamentPlanView:
    """Prepared provenance plus the effective current plan/schedule view.

    ``prepared_plan`` is ``None`` for tournaments created manually without a
    plan. ``effective_plan`` is ``None`` when the current layout cannot be
    represented as a valid E4.1 plan (no divisions or an empty division);
    ``divisions`` and ``schedule`` still describe the current state. Missing
    schedule cells for added divisions, changed planned-round counts, or manual
    tournaments are always listed explicitly in ``missing_schedule``.
    """

    prepared_plan: PreparedPlan | None
    effective_plan: TournamentPlan | None
    divisions: tuple[EffectivePlanDivision, ...]
    schedule: tuple[DivisionPairingSchedule, ...]
    missing_schedule: tuple[MissingScheduleEntry, ...]

    @property
    def has_schedule_gaps(self) -> bool:
        """Whether any current division/planned-round cell lacks a schedule default."""
        return bool(self.missing_schedule)

    @property
    def schedule_complete(self) -> bool:
        """Whether the current effective schedule covers every division/planned round."""
        return not self.missing_schedule

    def export_toml(self) -> str:
        """Export this effective plan as deterministic TOML, refusing incomplete plans."""
        return export_tournament_plan_toml(self)


def _unique_key(candidate: str, used: set[str]) -> str:
    if candidate not in used:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in used:
        suffix += 1
    return f"{candidate}-{suffix}"


def _option_value_to_json(value: PlanOptionValue) -> object:
    if isinstance(value, Mapping):
        return {key: _option_value_to_json(item) for key, item in sorted(value.items())}
    if isinstance(value, tuple):
        return [_option_value_to_json(item) for item in value]
    return value


def options_to_canonical_json(options: StrategyOptions) -> str:
    """Serialize resolved strategy options to deterministic canonical JSON."""
    mapping: object
    if isinstance(options, ManualOptions):
        mapping = {
            "boards": [
                {
                    "first_player": board.first_player,
                    "players": list(board.players),
                }
                for board in options.boards
            ],
            "byes": list(options.byes),
        }
    elif isinstance(options, SeededRandomOptions):
        mapping = {} if options.seed is None else {"seed": options.seed}
    elif isinstance(options, RoundRobinOptions):
        mapping = {}
    elif isinstance(options, (KingOfTheHillOptions, QueenOfTheHillOptions)):
        mapping = {} if options.seed is None else {"seed": options.seed}
    elif isinstance(options, SwissOptions):
        swiss_mapping: dict[str, object] = {"allowed_repeats": options.allowed_repeats}
        if options.seed is not None:
            swiss_mapping["seed"] = options.seed
        mapping = swiss_mapping
    elif isinstance(options, QuartileOptions):
        quartile_mapping: dict[str, object] = {}
        if options.block_start_round is not None:
            quartile_mapping["block_start_round"] = options.block_start_round
        if options.seed is not None:
            quartile_mapping["seed"] = options.seed
        mapping = quartile_mapping
    else:
        mapping = _option_value_to_json(options.values)
    return json.dumps(
        mapping,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _load_options_json(options_json: str, path: str) -> dict[str, object]:
    def reject_constant(value: str) -> object:
        raise ValueError(f"non-finite JSON number '{value}' is not allowed")

    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key '{key}'")
            result[key] = value
        return result

    try:
        loaded = json.loads(
            options_json,
            parse_constant=reject_constant,
            object_pairs_hook=object_pairs,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise TournamentPlanDerivationError(path, f"invalid options JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise TournamentPlanDerivationError(path, "options must be a JSON object")
    return loaded


def _manual_options_from_json(data: dict[str, object], path: str) -> ManualOptions:
    unknown = set(data) - {"boards", "byes"}
    if unknown:
        names = ", ".join(sorted(unknown))
        raise TournamentPlanDerivationError(path, f"unknown manual option fields: {names}")
    raw_boards = data.get("boards", [])
    if not isinstance(raw_boards, list):
        raise TournamentPlanDerivationError(path, "manual boards must be an array")
    boards: list[ManualBoard] = []
    for index, raw_board in enumerate(raw_boards):
        board_path = f"boards[{index}]"
        if not isinstance(raw_board, dict):
            raise TournamentPlanDerivationError(path, f"{board_path} must be an object")
        board_unknown = set(raw_board) - {"players", "first_player"}
        if board_unknown:
            raise TournamentPlanDerivationError(
                path,
                f"{board_path} has unknown fields: {', '.join(sorted(board_unknown))}",
            )
        raw_players = raw_board.get("players")
        if (
            not isinstance(raw_players, list)
            or len(raw_players) != 2
            or not all(isinstance(item, str) for item in raw_players)
        ):
            raise TournamentPlanDerivationError(
                path,
                f"{board_path}.players must contain exactly two player keys",
            )
        first_player = raw_board.get("first_player")
        if not isinstance(first_player, str):
            raise TournamentPlanDerivationError(
                path,
                f"{board_path}.first_player must be a player key",
            )
        try:
            boards.append(
                ManualBoard(
                    players=(raw_players[0], raw_players[1]),
                    first_player=first_player,
                )
            )
        except PlanValidationError as exc:
            raise TournamentPlanDerivationError(f"{path}.{board_path}", exc.message) from exc
    raw_byes = data.get("byes", [])
    if not isinstance(raw_byes, list) or not all(isinstance(item, str) for item in raw_byes):
        raise TournamentPlanDerivationError(path, "manual byes must be an array of player keys")
    try:
        return ManualOptions(boards=tuple(boards), byes=tuple(raw_byes))
    except PlanValidationError as exc:
        raise TournamentPlanDerivationError(path, exc.message) from exc


def _strategy_ref(strategy_identifier: str, strategy_version: str) -> PlanStrategyRef:
    try:
        return PlanStrategyRef(strategy_identifier, strategy_version)
    except PlanValidationError as exc:
        raise TournamentPlanDerivationError("strategy", exc.message) from exc


def options_from_canonical_json(
    strategy_identifier: str,
    strategy_version: str,
    options_json: str,
    *,
    path: str = "options_json",
) -> StrategyOptions:
    """Parse canonical options JSON into typed E4.1 strategy options."""
    data = _load_options_json(options_json, path)
    if strategy_identifier == "manual":
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy 'manual'",
            )
        return _manual_options_from_json(data, path)
    if strategy_identifier == "seeded_random":
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy 'seeded_random'",
            )
        unknown = set(data) - {"seed"}
        if unknown:
            raise TournamentPlanDerivationError(
                path,
                f"unknown seeded_random option fields: {', '.join(sorted(unknown))}",
            )
        seed = data.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise TournamentPlanDerivationError(path, "seed must be an integer or null")
        return SeededRandomOptions(seed=seed)
    if strategy_identifier == "round_robin":
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy 'round_robin'",
            )
        if data:
            raise TournamentPlanDerivationError(
                path,
                "round_robin does not accept options",
            )
        return RoundRobinOptions()
    if strategy_identifier in {"king_of_the_hill", "queen_of_the_hill"}:
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy '{strategy_identifier}'",
            )
        unknown = set(data) - {"seed"}
        if unknown:
            raise TournamentPlanDerivationError(
                path,
                f"unknown {strategy_identifier} option fields: {', '.join(sorted(unknown))}",
            )
        seed_value = data.get("seed")
        if seed_value is not None and (
            isinstance(seed_value, bool) or not isinstance(seed_value, int)
        ):
            raise TournamentPlanDerivationError(path, "seed must be an integer or null")
        if strategy_identifier == "king_of_the_hill":
            return KingOfTheHillOptions(seed=seed_value)
        return QueenOfTheHillOptions(seed=seed_value)
    if strategy_identifier == "swiss":
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy 'swiss'",
            )
        unknown = set(data) - {"allowed_repeats", "seed"}
        if unknown:
            raise TournamentPlanDerivationError(
                path,
                f"unknown swiss option fields: {', '.join(sorted(unknown))}",
            )
        allowed_value = data.get("allowed_repeats", 0)
        if (
            isinstance(allowed_value, bool)
            or not isinstance(allowed_value, int)
            or allowed_value < 0
        ):
            raise TournamentPlanDerivationError(
                path,
                "allowed_repeats must be a non-negative integer",
            )
        seed_value = data.get("seed")
        if seed_value is not None and (
            isinstance(seed_value, bool) or not isinstance(seed_value, int)
        ):
            raise TournamentPlanDerivationError(path, "seed must be an integer or null")
        return SwissOptions(allowed_repeats=allowed_value, seed=seed_value)
    if strategy_identifier == "quartile":
        if strategy_version != "1":
            raise TournamentPlanDerivationError(
                path,
                f"unsupported version '{strategy_version}' for strategy 'quartile'",
            )
        unknown = set(data) - {"block_start_round", "seed"}
        if unknown:
            raise TournamentPlanDerivationError(
                path,
                f"unknown quartile option fields: {', '.join(sorted(unknown))}",
            )
        block_value = data.get("block_start_round")
        if block_value is not None and (
            isinstance(block_value, bool) or not isinstance(block_value, int) or block_value <= 0
        ):
            raise TournamentPlanDerivationError(
                path,
                "block_start_round must be a positive integer or null",
            )
        seed_value = data.get("seed")
        if seed_value is not None and (
            isinstance(seed_value, bool) or not isinstance(seed_value, int)
        ):
            raise TournamentPlanDerivationError(path, "seed must be an integer or null")
        return QuartileOptions(block_start_round=block_value, seed=seed_value)
    try:
        return FutureStrategyOptions(cast("Mapping[str, PlanOptionValue]", data))
    except PlanValidationError as exc:
        raise TournamentPlanDerivationError(path, exc.message) from exc


def prepare_tournament_from_plan(
    plan: TournamentPlan,
    *,
    id_generator: IdGenerator,
) -> Tournament:
    """Resolve ``plan`` and create a setup-stage tournament at version 1.

    All identifiers are allocated exactly once through ``id_generator`` in
    deterministic resolved order: tournament, divisions in display order, then
    players division-by-division in display-number order. Invalid grouping or
    schedule configuration raises ``PlanValidationError`` before any IDs are
    allocated.
    """
    resolved: ResolvedPlan = resolve_plan(plan)

    tournament_id = id_generator.new_tournament_id()
    division_ids_by_key: dict[str, DivisionId] = {}
    for division in resolved.divisions:
        division_ids_by_key[division.key] = id_generator.new_division_id()

    player_ids_by_key: dict[str, PlayerId] = {}
    domain_divisions: list[Division] = []
    for division in resolved.divisions:
        division_id = division_ids_by_key[division.key]
        players: list[Player] = []
        for resolved_player in division.players:
            player_id = id_generator.new_player_id()
            player_ids_by_key[resolved_player.key] = player_id
            details = resolved_player.details
            players.append(
                Player(
                    id=player_id,
                    display_number=resolved_player.display_number,
                    details=DomainPlayerDetails(
                        name=details.name,
                        wespa_id=details.wespa_id,
                        rating=details.rating,
                        country=details.country,
                    ),
                )
            )
        domain_divisions.append(
            Division(
                id=division_id,
                name=division.name,
                players=tuple(players),
            )
        )

    canonical_json = serialize_plan_json(plan)
    prepared_plan = PreparedPlan.create(
        plan_version=plan.plan_version,
        canonical_json=canonical_json,
        player_ids_by_key=player_ids_by_key,
        division_ids_by_key=division_ids_by_key,
    )

    schedules: list[DivisionPairingSchedule] = []
    for division_schedule in resolved.schedule:
        division_id = division_ids_by_key[division_schedule.division_key]
        policies = tuple(
            RoundPairingPolicy(
                round_number=policy.round_number,
                strategy_identifier=policy.strategy.identifier,
                strategy_version=policy.strategy.version,
                options_json=options_to_canonical_json(policy.options),
                as_of_round=policy.as_of_round,
            )
            for policy in division_schedule.rounds
        )
        schedules.append(DivisionPairingSchedule(division_id=division_id, rounds=policies))

    return Tournament(
        id=tournament_id,
        name=plan.name,
        ruleset=DomainRulesetRef(plan.ruleset.identifier, plan.ruleset.version),
        planned_rounds=plan.planned_rounds,
        default_bye_spread=plan.default_bye_spread,
        default_forfeit_spread=plan.default_forfeit_spread,
        divisions=tuple(domain_divisions),
        prepared_plan=prepared_plan,
        pairing_schedule=tuple(schedules),
    )


def derive_tournament_plan_view(tournament: Tournament) -> TournamentPlanView:
    """Derive the current effective plan view from authoritative tournament state."""
    prepared = tournament.prepared_plan
    current_player_ids = {
        player.id for division in tournament.divisions for player in division.players
    }

    player_key_by_id: dict[PlayerId, str] = {}
    reserved_player_keys: set[str] = set()
    if prepared is not None:
        reserved_player_keys.update(prepared.player_ids_by_key)
        for key, player_id in prepared.player_ids_by_key.items():
            if player_id in current_player_ids:
                player_key_by_id[player_id] = key
    used_player_keys = set(reserved_player_keys)
    used_player_keys.update(player_key_by_id.values())
    for division in tournament.divisions:
        for player in division.players:
            if player.id in player_key_by_id:
                continue
            key = _unique_key(f"player-{player.id}", used_player_keys)
            used_player_keys.add(key)
            player_key_by_id[player.id] = key

    current_division_ids = {division.id for division in tournament.divisions}
    division_key_by_id: dict[DivisionId, str] = {}
    reserved_division_keys: set[str] = set()
    if prepared is not None:
        reserved_division_keys.update(prepared.division_ids_by_key)
        for key, division_id in prepared.division_ids_by_key.items():
            if division_id in current_division_ids:
                division_key_by_id[division_id] = key
    used_division_keys = set(reserved_division_keys)
    used_division_keys.update(division_key_by_id.values())
    for division in tournament.divisions:
        if division.id in division_key_by_id:
            continue
        key = _unique_key(f"division-{division.id}", used_division_keys)
        used_division_keys.add(key)
        division_key_by_id[division.id] = key

    effective_divisions: list[EffectivePlanDivision] = []
    effective_plan_players: list[PlanPlayer] = []
    for order, division in enumerate(tournament.divisions, start=1):
        effective_players: list[EffectivePlanPlayer] = []
        for player in division.players:
            key = player_key_by_id[player.id]
            details = PlanPlayerDetails(
                name=player.details.name,
                wespa_id=player.details.wespa_id,
                rating=player.details.rating,
                country=player.details.country,
            )
            effective_players.append(
                EffectivePlanPlayer(
                    key=key,
                    player_id=player.id,
                    display_number=player.display_number,
                    details=details,
                )
            )
            effective_plan_players.append(PlanPlayer(key=key, details=details))
        effective_divisions.append(
            EffectivePlanDivision(
                division_id=division.id,
                key=division_key_by_id[division.id],
                name=division.name,
                order=order,
                players=tuple(effective_players),
            )
        )

    stored_schedule = {entry.division_id: entry for entry in tournament.pairing_schedule}
    effective_schedules: list[DivisionPairingSchedule] = []
    missing_schedule: list[MissingScheduleEntry] = []
    for division in tournament.divisions:
        division_key = division_key_by_id[division.id]
        stored = stored_schedule.get(division.id)
        policies: list[RoundPairingPolicy] = []
        for round_number in range(1, tournament.planned_rounds + 1):
            policy = None if stored is None else stored.policy_for(round_number)
            if policy is None:
                missing_schedule.append(
                    MissingScheduleEntry(
                        division_id=division.id,
                        division_key=division_key,
                        division_name=division.name,
                        round_number=round_number,
                    )
                )
            else:
                policies.append(policy)
        if policies:
            effective_schedules.append(
                DivisionPairingSchedule(
                    division_id=division.id,
                    rounds=tuple(policies),
                )
            )

    effective_plan: TournamentPlan | None = None
    if tournament.divisions and all(division.players for division in tournament.divisions):
        grouping = ExplicitGroupingConfig(
            divisions=tuple(
                ExplicitDivisionConfig(
                    key=division.key,
                    name=division.name,
                    players=tuple(player.key for player in division.players),
                )
                for division in effective_divisions
            )
        )
        schedule_entries: list[ScheduleEntry] = []
        for division_schedule in effective_schedules:
            division_key = division_key_by_id[division_schedule.division_id]
            for policy in division_schedule.rounds:
                path = (
                    f"division[{division_schedule.division_id}]."
                    f"round[{policy.round_number}].options"
                )
                options = options_from_canonical_json(
                    policy.strategy_identifier,
                    policy.strategy_version,
                    policy.options_json,
                    path=path,
                )
                try:
                    schedule_entries.append(
                        ScheduleEntry(
                            division_key=division_key,
                            rounds=RoundSelector(
                                ranges=(RoundRange(policy.round_number, policy.round_number),)
                            ),
                            strategy=_strategy_ref(
                                policy.strategy_identifier,
                                policy.strategy_version,
                            ),
                            options=options,
                            as_of_round=policy.as_of_round,
                        )
                    )
                except PlanValidationError as exc:
                    raise TournamentPlanDerivationError(path, exc.message) from exc
        effective_plan = TournamentPlan(
            name=tournament.name,
            planned_rounds=tournament.planned_rounds,
            ruleset=PlanRulesetRef(
                tournament.ruleset.identifier,
                tournament.ruleset.version,
            ),
            players=tuple(effective_plan_players),
            grouping=grouping,
            schedule=ScheduleConfig(entries=tuple(schedule_entries)),
            plan_version=PLAN_VERSION,
            default_bye_spread=tournament.default_bye_spread,
            default_forfeit_spread=tournament.default_forfeit_spread,
        )

    return TournamentPlanView(
        prepared_plan=prepared,
        effective_plan=effective_plan,
        divisions=tuple(effective_divisions),
        schedule=tuple(effective_schedules),
        missing_schedule=tuple(missing_schedule),
    )


def export_tournament_plan_toml(view: TournamentPlanView) -> str:
    """Return deterministic TOML for a complete valid effective plan.

    Raises :class:`TournamentPlanExportError` when the effective layout cannot
    be represented, schedule defaults are missing, or the resulting plan does
    not fully resolve. No schedule policies are invented.
    """
    reasons: list[str] = []
    if view.effective_plan is None:
        if not view.divisions:
            reasons.append("the tournament has no divisions")
        else:
            reasons.append("every division must contain at least one player")
    if view.missing_schedule:
        preview = ", ".join(
            f"{entry.division_key} round {entry.round_number}"
            for entry in view.missing_schedule[:5]
        )
        suffix = "" if len(view.missing_schedule) <= 5 else " (and more)"
        reasons.append(
            f"{len(view.missing_schedule)} division/round schedule entries are missing: "
            f"{preview}{suffix}"
        )
    if reasons:
        raise TournamentPlanExportError(reasons)
    effective_plan = view.effective_plan
    assert effective_plan is not None
    try:
        resolve_plan(effective_plan)
    except PlanValidationError as exc:
        raise TournamentPlanExportError((f"effective plan is not valid: {exc}",)) from exc
    return emit_plan_toml(effective_plan)


# Convenient aliases for callers using plan-oriented naming.
emit_effective_plan_toml = export_tournament_plan_toml


__all__ = [
    "EffectivePlanDivision",
    "EffectivePlanPlayer",
    "MissingScheduleEntry",
    "TournamentPlanView",
    "derive_tournament_plan_view",
    "emit_effective_plan_toml",
    "export_tournament_plan_toml",
    "options_from_canonical_json",
    "options_to_canonical_json",
    "prepare_tournament_from_plan",
]
