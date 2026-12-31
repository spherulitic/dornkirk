"""Deterministic run artifacts (JSON, self-contained HTML, and output safety).

A simulation run directory contains the portable SQLite tournament file
``tournament.db`` produced by the runner, a versioned machine-readable
``run.json``, and a self-contained ``report.html`` with inline CSS and escaped
text (no external assets, scripts, or network access).

The builder never writes to the database. It serializes the immutable
:class:`~dornkirk.simulation.runner.SimulationRunResult` into deterministic
JSON-compatible values: UUIDs and domain IDs become strings, enums become their
string values, mappings are key-sorted, dataclasses become mappings, and audit or
diagnostic values are converted safely. For the same plan, scenario, seeds,
versions, and deterministic runner, the generated JSON and HTML are byte-for-byte
identical; the SQLite file's logical state is likewise deterministic (SQLite file
bytes are not promised to be identical).
"""

from __future__ import annotations

import dataclasses
import hashlib
import html
import json
import math
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from uuid import UUID

from dornkirk.application import (
    AuditEntry,
    JsonObject,
    JsonValue,
    options_to_canonical_json,
)
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    DivisionId,
    GameOutcome,
    PlayerId,
    Round,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
)
from dornkirk.pairing import Diagnostic
from dornkirk.rules import DivisionStandings, calculate_standings
from dornkirk.simulation.dummy import DUMMY_ALGORITHM_VERSION
from dornkirk.simulation.errors import ArtifactOutputError
from dornkirk.simulation.invariants import InvariantViolation
from dornkirk.simulation.prng import PRNG_VERSION
from dornkirk.simulation.runner import (
    RecordedGameResult,
    SimulationFailure,
    SimulationRunResult,
    run_simulation,
)
from dornkirk.simulation.scenario import SCENARIO_VERSION, SimulationScenario
from dornkirk.simulation.seeds import SEED_DERIVATION_VERSION
from dornkirk.storage.migrations import MIGRATIONS
from dornkirk.tournament_plan import (
    PLAN_VERSION,
    TournamentPlan,
    plan_digest,
    plan_to_mapping,
    resolve_plan,
    serialize_plan_json,
)

RUN_ARTIFACT_SCHEMA_VERSION = 1
BATCH_ARTIFACT_SCHEMA_VERSION = 1
SIMULATION_RUNNER_VERSION = 1

RUN_ARTIFACT_JSON_FILENAME = "run.json"
RUN_ARTIFACT_HTML_FILENAME = "report.html"
BATCH_ARTIFACT_JSON_FILENAME = "batch.json"
BATCH_ARTIFACT_HTML_FILENAME = "batch_report.html"
TOURNAMENT_DATABASE_FILENAME = "tournament.db"

_RUN_ARTIFACT_KIND = "dornkirk.simulation.run"
_BATCH_ARTIFACT_KIND = "dornkirk.simulation.batch"


def artifact_json_value(value: object) -> JsonValue:
    """Convert an arbitrary Dornkirk/standard value to deterministic JSON data.

    Supported conversions include ``None``, booleans, strings, finite numbers,
    ``UUID``, domain IDs, ``Decimal`` (as a string), timezone-aware or naive
    ``datetime`` (ISO 8601 string), ``Path`` (string), enums (their values),
    mappings (key-sorted with string keys), sequences/sets (as arrays),
    diagnostics, audit values, and dataclass instances (field mappings).
    """

    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return artifact_json_value(value.value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (TournamentId, DivisionId, PlayerId)):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite floats are not valid deterministic JSON values")
        return value
    if isinstance(value, Mapping):
        mapping = value
        result: JsonObject = {}
        for raw_key, item in sorted(mapping.items(), key=lambda pair: str(pair[0])):
            key = raw_key if isinstance(raw_key, str) else str(raw_key)
            result[key] = artifact_json_value(item)
        return result
    if isinstance(value, (list, tuple)):
        return [artifact_json_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [artifact_json_value(item) for item in sorted(value, key=repr)]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        result = {}
        for field in dataclasses.fields(value):
            result[field.name] = artifact_json_value(getattr(value, field.name))
        return result
    raise TypeError(f"cannot convert {type(value).__name__} to deterministic JSON")


def diagnostic_to_mapping(diagnostic: Diagnostic) -> JsonObject:
    """Serialize one pairing diagnostic into a deterministic JSON object."""

    return {
        "code": diagnostic.code.value,
        "message": diagnostic.message,
        "context": artifact_json_value(diagnostic.context),
    }


def failure_to_mapping(failure: SimulationFailure) -> JsonObject:
    """Serialize one structured simulation failure for run or batch artifacts."""

    return {
        "phase": failure.phase.value,
        "operation": failure.operation,
        "code": failure.code,
        "error_type": failure.error_type,
        "message": failure.message,
        "master_seed": failure.master_seed,
        "seed": failure.seed,
        "division_key": failure.division_key,
        "round_number": failure.round_number,
        "board_number": failure.board_number,
        "diagnostics": [diagnostic_to_mapping(item) for item in failure.diagnostics],
        "context": artifact_json_value(failure.context),
    }


def _mapping_object(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise TypeError("expected a JSON object")
    return value


def _options_json_value(raw: str) -> JsonValue:
    parsed = json.loads(raw)
    return artifact_json_value(parsed)


def _ruleset_mapping(identifier: str, version: str) -> JsonObject:
    return {"identifier": identifier, "version": version}


def _scenario_mapping(scenario: SimulationScenario) -> JsonObject:
    scripted: list[JsonValue] = []
    for item in scenario.scripted_results:
        entry: JsonObject = {
            "division": item.division_key,
            "round": item.round_number,
            "board": item.board_number,
            "score_1": item.score_1,
            "score_2": item.score_2,
        }
        if item.players is not None:
            entry["players"] = list(item.players)
        scripted.append(entry)
    return {
        "scenario_version": scenario.scenario_version,
        "master_seed": scenario.master_seed,
        "dummy_results": {"rating_influence": scenario.dummy_results.rating_influence},
        "scripted_results": scripted,
    }


def _resolved_plan_mapping(plan: TournamentPlan) -> JsonObject:
    resolved = resolve_plan(plan)
    divisions: list[JsonValue] = []
    for division in resolved.divisions:
        players: list[JsonValue] = []
        for player in division.players:
            details = player.details
            players.append(
                {
                    "key": player.key,
                    "display_number": player.display_number,
                    "name": details.name,
                    "wespa_id": details.wespa_id,
                    "rating": details.rating,
                    "country": details.country,
                }
            )
        divisions.append(
            {
                "key": division.key,
                "name": division.name,
                "order": division.order,
                "players": players,
            }
        )
    schedule: list[JsonValue] = []
    for division_schedule in resolved.schedule:
        rounds: list[JsonValue] = []
        for policy in division_schedule.rounds:
            rounds.append(
                {
                    "round_number": policy.round_number,
                    "strategy_identifier": policy.strategy.identifier,
                    "strategy_version": policy.strategy.version,
                    "as_of_round": policy.as_of_round,
                    "options": _options_json_value(options_to_canonical_json(policy.options)),
                }
            )
        schedule.append({"division_key": division_schedule.division_key, "rounds": rounds})
    return {"divisions": divisions, "schedule": schedule}


def _plan_section(result: SimulationRunResult) -> JsonObject:
    mapping: JsonValue
    canonical_json: str | None
    digest: str
    errors: list[JsonValue] = []
    try:
        mapping = artifact_json_value(plan_to_mapping(result.plan))
    except Exception as exc:
        mapping = None
        errors.append(
            {
                "phase": "plan_mapping",
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": str(exc),
            }
        )
    try:
        canonical_json = serialize_plan_json(result.plan)
    except Exception as exc:
        canonical_json = None
        errors.append(
            {
                "phase": "plan_canonical_json",
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": str(exc),
            }
        )
    try:
        digest = result.plan_digest or plan_digest(result.plan)
    except Exception:
        digest = result.plan_digest
    resolved: JsonValue
    try:
        resolved = _resolved_plan_mapping(result.plan)
    except Exception as exc:
        resolved = None
        errors.append(
            {
                "phase": "plan_resolution",
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": str(exc),
            }
        )
    section: JsonObject = {
        "plan_version": result.plan.plan_version,
        "mapping": mapping,
        "canonical_json": canonical_json,
        "digest": digest,
        "resolved": resolved,
    }
    if errors:
        section["errors"] = errors
    return section


def _prepared_plan_mapping(tournament: Tournament | None) -> JsonValue:
    if tournament is None or tournament.prepared_plan is None:
        return None
    prepared = tournament.prepared_plan
    return {
        "plan_version": prepared.plan_version,
        "canonical_json": prepared.canonical_json,
        "digest": prepared.digest,
        "player_ids_by_key": artifact_json_value(prepared.player_ids_by_key),
        "division_ids_by_key": artifact_json_value(prepared.division_ids_by_key),
    }


def _effective_plan_mapping(view_plan: TournamentPlan | None) -> JsonValue:
    if view_plan is None:
        return None
    return {
        "plan_version": view_plan.plan_version,
        "mapping": artifact_json_value(plan_to_mapping(view_plan)),
        "canonical_json": serialize_plan_json(view_plan),
        "digest": plan_digest(view_plan),
    }


def _schedule_mapping(tournament: Tournament | None) -> list[JsonValue]:
    if tournament is None:
        return []
    items: list[JsonValue] = []
    for schedule in tournament.pairing_schedule:
        rounds: list[JsonValue] = []
        for policy in schedule.rounds:
            rounds.append(
                {
                    "round_number": policy.round_number,
                    "strategy_identifier": policy.strategy_identifier,
                    "strategy_version": policy.strategy_version,
                    "as_of_round": policy.as_of_round,
                    "options": artifact_json_value(json.loads(policy.options_json)),
                }
            )
        items.append({"division_id": str(schedule.division_id), "rounds": rounds})
    return items


def _provenance_mapping(round_: Round) -> JsonValue:
    provenance = round_.pairing_provenance
    if provenance is None:
        return None
    snapshot_value: JsonValue
    try:
        snapshot_value = artifact_json_value(json.loads(provenance.input_snapshot))
    except (ValueError, TypeError):
        snapshot_value = provenance.input_snapshot
    snapshot_digest = hashlib.sha256(provenance.input_snapshot.encode("utf-8")).hexdigest()
    return {
        "ruleset": _ruleset_mapping(provenance.ruleset.identifier, provenance.ruleset.version),
        "strategy_identifier": provenance.strategy_identifier,
        "strategy_version": provenance.strategy_version,
        "seed": provenance.seed,
        "input_snapshot_sha256": snapshot_digest,
        "input_snapshot": snapshot_value,
    }


def _board_mapping(
    board: Board,
    player_keys: Mapping[str, str],
) -> JsonObject:
    outcome_mapping: JsonValue
    outcome = board.outcome
    if isinstance(outcome, GameOutcome):
        outcome_mapping = {
            "kind": "game",
            "score_1": outcome.score_1,
            "score_2": outcome.score_2,
        }
    elif isinstance(outcome, ByeForfeitOutcome):
        outcome_mapping = {
            "kind": "bye_forfeit",
            "bye_player_id": str(outcome.bye_player_id),
            "bye_player_key": player_keys.get(str(outcome.bye_player_id)),
            "bye_spread": outcome.bye_spread,
            "forfeit_spread": outcome.forfeit_spread,
        }
    else:
        outcome_mapping = None
    first_player = board.first_player_id
    return {
        "board_number": board.number,
        "players": [str(player_id) for player_id in board.players],
        "player_keys": [player_keys.get(str(player_id)) for player_id in board.players],
        "first_player_id": None if first_player is None else str(first_player),
        "first_player_key": (None if first_player is None else player_keys.get(str(first_player))),
        "outcome": outcome_mapping,
    }


def _standalone_mapping(
    outcome: StandaloneOutcome,
    player_keys: Mapping[str, str],
) -> JsonObject:
    return {
        "player_id": str(outcome.player_id),
        "player_key": player_keys.get(str(outcome.player_id)),
        "kind": outcome.kind.value,
        "spread": outcome.spread,
    }


def _round_mapping(round_: Round, player_keys: Mapping[str, str]) -> JsonObject:
    boards: list[JsonValue] = [_board_mapping(board, player_keys) for board in round_.boards]
    standalone: list[JsonValue] = [
        _standalone_mapping(item, player_keys) for item in round_.standalone_outcomes
    ]
    byes: list[JsonValue] = [
        {
            "player_id": str(item.player_id),
            "player_key": player_keys.get(str(item.player_id)),
            "spread": item.spread,
        }
        for item in round_.standalone_outcomes
        if item.kind is StandaloneOutcomeKind.BYE
    ]
    return {
        "round_number": round_.number,
        "status": round_.status.value,
        "participants": (
            None
            if round_.participants is None
            else [str(player_id) for player_id in round_.participants]
        ),
        "boards": boards,
        "standalone_outcomes": standalone,
        "byes": byes,
        "pairing_provenance": _provenance_mapping(round_),
    }


def _key_lookup(
    tournament: Tournament | None,
    view_divisions: tuple[object, ...] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    division_keys: dict[str, str] = {}
    player_keys: dict[str, str] = {}
    if view_divisions is not None:
        for division in view_divisions:
            division_id = getattr(division, "division_id", None)
            division_key = getattr(division, "key", None)
            if division_id is not None and isinstance(division_key, str):
                division_keys[str(division_id)] = division_key
            for player in getattr(division, "players", ()):
                player_id = getattr(player, "player_id", None)
                player_key = getattr(player, "key", None)
                if player_id is not None and isinstance(player_key, str):
                    player_keys[str(player_id)] = player_key
    if tournament is not None and tournament.prepared_plan is not None:
        prepared = tournament.prepared_plan
        for key, division_id in prepared.division_ids_by_key.items():
            division_keys.setdefault(str(division_id), key)
        for key, player_id in prepared.player_ids_by_key.items():
            player_keys.setdefault(str(player_id), key)
    return division_keys, player_keys


def _divisions_mapping(
    tournament: Tournament | None,
    division_keys: Mapping[str, str],
    player_keys: Mapping[str, str],
) -> list[JsonValue]:
    if tournament is None:
        return []
    result: list[JsonValue] = []
    for order, division in enumerate(tournament.divisions, start=1):
        players: list[JsonValue] = []
        for player in division.players:
            details = player.details
            players.append(
                {
                    "player_id": str(player.id),
                    "player_key": player_keys.get(str(player.id)),
                    "display_number": player.display_number,
                    "name": details.name,
                    "wespa_id": details.wespa_id,
                    "rating": details.rating,
                    "country": details.country,
                    "status": player.status.value,
                }
            )
        rounds: list[JsonValue] = [
            _round_mapping(round_, player_keys) for round_ in division.rounds
        ]
        result.append(
            {
                "division_id": str(division.id),
                "division_key": division_keys.get(str(division.id)),
                "name": division.name,
                "order": order,
                "players": players,
                "rounds": rounds,
            }
        )
    return result


def _standings_mapping(
    standings: tuple[DivisionStandings, ...],
    division_keys: Mapping[str, str],
    player_keys: Mapping[str, str],
) -> list[JsonValue]:
    result: list[JsonValue] = []
    for division_standings in standings:
        rows: list[JsonValue] = []
        for row in division_standings.rows:
            rows.append(
                {
                    "rank": row.rank,
                    "player_id": str(row.player_id),
                    "player_key": player_keys.get(str(row.player_id)),
                    "display_number": row.display_number,
                    "player_name": row.player_name,
                    "player_status": row.player_status.value,
                    "wins": row.wins,
                    "draws": row.draws,
                    "losses": row.losses,
                    "byes": row.byes,
                    "forfeits": row.forfeits,
                    "games_played": row.games_played,
                    "points_half_units": row.points_half_units,
                    "points": str(row.points),
                    "spread": row.spread,
                }
            )
        result.append(
            {
                "division_id": str(division_standings.division_id),
                "division_key": division_keys.get(str(division_standings.division_id)),
                "division_name": division_standings.division_name,
                "ruleset": _ruleset_mapping(
                    division_standings.ruleset.identifier,
                    division_standings.ruleset.version,
                ),
                "rows": rows,
            }
        )
    return result


def _collect_standings(
    result: SimulationRunResult,
    tournament: Tournament | None,
) -> tuple[tuple[DivisionStandings, ...], list[JsonValue]]:
    if result.standings:
        return result.standings, []
    if tournament is None:
        return (), []
    derived: list[DivisionStandings] = []
    errors: list[JsonValue] = []
    for division in tournament.divisions:
        try:
            derived.append(calculate_standings(tournament, division.id))
        except Exception as exc:
            errors.append(
                {
                    "division_id": str(division.id),
                    "division_name": division.name,
                    "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                    "message": str(exc),
                }
            )
    return tuple(derived), errors


def _audit_mapping(entry: AuditEntry) -> JsonObject:
    return {
        "version": entry.version,
        "timestamp": entry.timestamp.isoformat(),
        "operation": entry.operation,
        "actor": {
            "identifier": entry.actor.identifier,
            "display_name": entry.actor.display_name,
        },
        "source": entry.source.value,
        "details": artifact_json_value(entry.details_dict()),
    }


def _game_result_mapping(
    item: RecordedGameResult,
    division_keys: Mapping[str, str],
    player_keys: Mapping[str, str],
) -> JsonObject:
    return {
        "division_key": item.division_key,
        "round_number": item.round_number,
        "board_number": item.board_number,
        "player_1_id": str(item.player_1_id),
        "player_1_key": player_keys.get(str(item.player_1_id)),
        "player_2_id": str(item.player_2_id),
        "player_2_key": player_keys.get(str(item.player_2_id)),
        "score_1": item.score_1,
        "score_2": item.score_2,
        "source": item.source.value,
        "seed": item.seed,
    }


def _invariant_mapping(violation: InvariantViolation) -> JsonObject:
    return {
        "code": violation.code.value,
        "message": violation.message,
        "division_key": violation.division_key,
        "round_number": violation.round_number,
        "board_number": violation.board_number,
        "context": artifact_json_value(violation.context),
    }


def _versions_mapping() -> JsonObject:
    return {
        "artifact_schema": RUN_ARTIFACT_SCHEMA_VERSION,
        "plan_format": PLAN_VERSION,
        "tournament_schema": MIGRATIONS[-1].version,
        "scenario": SCENARIO_VERSION,
        "seed_derivation": SEED_DERIVATION_VERSION,
        "dummy_algorithm": DUMMY_ALGORITHM_VERSION,
        "simulation_prng": PRNG_VERSION,
        "simulation_runner": SIMULATION_RUNNER_VERSION,
    }


def _summary_mapping(
    result: SimulationRunResult,
    tournament: Tournament | None,
    divisions_mapping: list[JsonValue],
) -> JsonObject:
    round_count = 0
    completed_round_count = 0
    board_count = 0
    standalone_count = 0
    for division_value in divisions_mapping:
        if not isinstance(division_value, dict):
            continue
        rounds = division_value.get("rounds")
        if not isinstance(rounds, list):
            continue
        round_count += len(rounds)
        for round_value in rounds:
            if not isinstance(round_value, dict):
                continue
            if round_value.get("status") == "completed":
                completed_round_count += 1
            boards = round_value.get("boards")
            standalone = round_value.get("standalone_outcomes")
            if isinstance(boards, list):
                board_count += len(boards)
            if isinstance(standalone, list):
                standalone_count += len(standalone)
    return {
        "status": result.status.value,
        "ok": result.ok,
        "tournament_name": result.plan.name,
        "tournament_id": (None if result.tournament_id is None else str(result.tournament_id)),
        "tournament_status": None if tournament is None else tournament.status.value,
        "state_version": None if tournament is None else tournament.state_version,
        "plan_digest": result.plan_digest,
        "master_seed": result.master_seed,
        "planned_rounds": result.plan.planned_rounds,
        "division_count": 0 if tournament is None else len(tournament.divisions),
        "player_count": (
            0
            if tournament is None
            else sum(len(division.players) for division in tournament.divisions)
        ),
        "round_count": round_count,
        "completed_round_count": completed_round_count,
        "board_count": board_count,
        "standalone_outcome_count": standalone_count,
        "recorded_result_count": len(result.game_results),
        "pairing_seed_count": len(result.pairing_seeds),
        "dummy_result_count": len(result.dummy_inputs),
        "proposal_count": len(result.executed_proposals),
        "audit_entry_count": len(result.audit_history),
        "failure_count": len(result.failures),
        "invariant_violation_count": len(result.invariant_violations),
    }


def build_run_artifact(result: SimulationRunResult) -> JsonObject:
    """Build the deterministic JSON-compatible artifact mapping for one run.

    The mapping includes schema/version metadata, the canonical plan snapshot and
    digest, scenario metadata, seeds, versions, prepared and effective plan
    summaries, divisions/players/rounds/boards/orientation/byes/provenance,
    recorded results, derived standings, audit history, failures and pairing
    diagnostics, invariant check results, and the run summary. Failed or partial
    runs are represented safely without requiring a tournament to exist.
    """

    tournament = result.tournament
    view: object | None = None
    plan_view_error: JsonObject | None = None
    effective_plan: TournamentPlan | None = None
    missing_schedule: list[JsonValue] = []
    view_divisions: tuple[object, ...] | None = None
    if tournament is not None:
        try:
            from dornkirk.application import derive_tournament_plan_view

            view = derive_tournament_plan_view(tournament)
            effective_plan = getattr(view, "effective_plan", None)
            raw_missing = getattr(view, "missing_schedule", ())
            missing_schedule = [artifact_json_value(item) for item in raw_missing]
            raw_divisions = getattr(view, "divisions", ())
            view_divisions = tuple(raw_divisions)
        except Exception as exc:
            plan_view_error = {
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": str(exc),
            }
    division_keys, player_keys = _key_lookup(tournament, view_divisions)
    divisions = _divisions_mapping(tournament, division_keys, player_keys)
    standings, standings_errors = _collect_standings(result, tournament)
    standings_section = _standings_mapping(standings, division_keys, player_keys)

    pairing_diagnostics: list[JsonValue] = []
    failures_section: list[JsonValue] = []
    for failure_index, failure in enumerate(result.failures):
        failures_section.append(failure_to_mapping(failure))
        for diagnostic in failure.diagnostics:
            item = diagnostic_to_mapping(diagnostic)
            item.update(
                {
                    "failure_index": failure_index,
                    "phase": failure.phase.value,
                    "operation": failure.operation,
                    "master_seed": failure.master_seed,
                    "seed": failure.seed,
                    "division_key": failure.division_key,
                    "round_number": failure.round_number,
                    "board_number": failure.board_number,
                }
            )
            pairing_diagnostics.append(item)

    pairing_seeds: list[JsonValue] = []
    for record in result.pairing_seeds:
        pairing_seeds.append(
            {
                "division_key": record.division_key,
                "round_number": record.round_number,
                "strategy_identifier": record.strategy_identifier,
                "strategy_version": record.strategy_version,
                "seed": record.seed,
                "source": record.source.value,
            }
        )
    dummy_inputs: list[JsonValue] = []
    for dummy_input in result.dummy_inputs:
        dummy_inputs.append(
            {
                "division_key": dummy_input.division_key,
                "round_number": dummy_input.round_number,
                "board_number": dummy_input.board_number,
                "player_1_id": dummy_input.player_1_id,
                "player_2_id": dummy_input.player_2_id,
                "player_1_rating": dummy_input.player_1_rating,
                "player_2_rating": dummy_input.player_2_rating,
                "rating_influence": dummy_input.rating_influence,
                "derived_seed": dummy_input.derived_seed,
            }
        )

    artifact: JsonObject = {
        "artifact_schema_version": RUN_ARTIFACT_SCHEMA_VERSION,
        "kind": _RUN_ARTIFACT_KIND,
        "status": result.status.value,
        "ok": result.ok,
        "summary": _summary_mapping(result, tournament, divisions),
        "versions": _versions_mapping(),
        "ruleset": _ruleset_mapping(
            result.plan.ruleset.identifier,
            result.plan.ruleset.version,
        ),
        "plan": _plan_section(result),
        "scenario": _scenario_mapping(result.scenario),
        "seeds": {
            "master_seed": result.master_seed,
            "pairing": pairing_seeds,
            "dummy_results": dummy_inputs,
        },
        "prepared_plan": _prepared_plan_mapping(tournament),
        "effective_plan": _effective_plan_mapping(effective_plan),
        "schedule": _schedule_mapping(tournament),
        "missing_schedule": missing_schedule,
        "divisions": divisions,
        "recorded_results": [
            _game_result_mapping(item, division_keys, player_keys) for item in result.game_results
        ],
        "standings": standings_section,
        "executed_proposals": [
            {
                "proposal_id": record.proposal_id,
                "operation": record.operation,
                "state_version": record.state_version,
                "confirmation_policy": record.confirmation_policy.value,
            }
            for record in result.executed_proposals
        ],
        "audit_history": [_audit_mapping(entry) for entry in result.audit_history],
        "failures": failures_section,
        "pairing_diagnostics": pairing_diagnostics,
        "invariants": {
            "ok": not result.invariant_violations,
            "violation_count": len(result.invariant_violations),
            "violations": [_invariant_mapping(item) for item in result.invariant_violations],
        },
    }
    if standings_errors:
        artifact["standings_errors"] = standings_errors
    if plan_view_error is not None:
        artifact["plan_view_error"] = plan_view_error
    return artifact


def run_artifact_to_json(artifact: Mapping[str, object]) -> str:
    """Serialize a built run artifact to deterministic, pretty JSON text."""

    normalized = artifact_json_value(artifact)
    return (
        json.dumps(
            normalized,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )


def serialize_run_json(result: SimulationRunResult) -> str:
    """Build and serialize the deterministic ``run.json`` text for one result."""

    return run_artifact_to_json(build_run_artifact(result))


def _text(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(artifact_json_value(value), sort_keys=True, ensure_ascii=False)


def _escaped(value: object) -> str:
    return html.escape(_text(value), quote=True)


def _get(mapping: Mapping[str, object] | None, *keys: str) -> object:
    current: object = mapping
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _table(headers: list[str], rows: list[list[object]]) -> str:
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    if not rows:
        return (
            f"<table><thead><tr>{head}</tr></thead>"
            f'<tbody><tr><td colspan="{len(headers)}" class="empty">'
            "No entries recorded.</td></tr></tbody></table>"
        )
    body_parts: list[str] = []
    for row in rows:
        cells = "".join(f"<td>{_escaped(cell)}</td>" for cell in row)
        body_parts.append(f"<tr>{cells}</tr>")
    return (
        f"<table><thead><tr>{head}</tr></thead><tbody>" + "".join(body_parts) + "</tbody></table>"
    )


def _pre_json(value: object) -> str:
    rendered = json.dumps(artifact_json_value(value), sort_keys=True, indent=2, ensure_ascii=False)
    return html.escape(rendered, quote=True)


_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 1.5rem; font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  color: #17202a; background: #f6f7f9; line-height: 1.45;
}
main { max-width: 1180px; margin: 0 auto; }
h1 { margin: 0 0 .25rem; font-size: 1.8rem; }
h2 { margin-top: 2rem; border-bottom: 2px solid #d8dee6; padding-bottom: .35rem; }
h3 { margin-top: 1.4rem; }
.subtitle { color: #52616f; margin: 0 0 1rem; }
.badge { display: inline-block; padding: .15rem .55rem; border-radius: 999px;
  font-weight: 700; text-transform: uppercase; font-size: .78rem; }
.ok { background: #d8f3df; color: #146c37; }
.failed { background: #fde2e2; color: #9d1c1c; }
.neutral { background: #e4e9f0; color: #334155; }
section.card { background: #fff; border: 1px solid #d8dee6; border-radius: .5rem;
  padding: 1rem; margin: 1rem 0; overflow-x: auto; }
table { border-collapse: collapse; width: 100%; margin: .5rem 0; font-size: .92rem; }
th, td { border: 1px solid #d8dee6; padding: .38rem .5rem; text-align: left;
  vertical-align: top; }
th { background: #eef2f6; }
td.empty { color: #667085; font-style: italic; }
.keyvals { display: grid; grid-template-columns: minmax(12rem, max-content) 1fr;
  gap: .35rem 1rem; }
.keyvals dt { font-weight: 650; color: #344054; }
.keyvals dd { margin: 0; overflow-wrap: anywhere; }
pre { background: #f1f4f8; border: 1px solid #d8dee6; border-radius: .35rem;
  padding: .75rem; overflow-x: auto; font-size: .82rem; white-space: pre-wrap;
  overflow-wrap: anywhere; }
details { margin: .35rem 0; }
summary { cursor: pointer; font-weight: 600; }
.failure { border-left: 4px solid #c62828; padding-left: .75rem; margin: .75rem 0; }
.round { border-top: 1px dashed #cdd5df; padding-top: .75rem; margin-top: .75rem; }
.small { font-size: .85rem; color: #52616f; }
code { background: #eef2f6; padding: .05rem .25rem; border-radius: .25rem; }
"""


def _render_summary(artifact: Mapping[str, object]) -> str:
    summary = _get(artifact, "summary")
    versions = _get(artifact, "versions")
    ruleset = _get(artifact, "ruleset")
    rows: list[list[object]] = []
    if isinstance(summary, Mapping):
        for key in (
            "status",
            "ok",
            "tournament_name",
            "tournament_id",
            "tournament_status",
            "state_version",
            "plan_digest",
            "master_seed",
            "planned_rounds",
            "division_count",
            "player_count",
            "round_count",
            "completed_round_count",
            "board_count",
            "standalone_outcome_count",
            "recorded_result_count",
            "pairing_seed_count",
            "dummy_result_count",
            "proposal_count",
            "audit_entry_count",
            "failure_count",
            "invariant_violation_count",
        ):
            rows.append([key, summary.get(key)])
    if ruleset is not None:
        rows.append(["ruleset", ruleset])
    if versions is not None:
        rows.append(["versions", versions])
    body = "".join(f"<dt>{_escaped(k)}</dt><dd>{_escaped(v)}</dd>" for k, v in rows)
    return f'<section class="card"><h2>Summary</h2><dl class="keyvals">{body}</dl></section>'


def _render_plan(artifact: Mapping[str, object]) -> str:
    plan = _get(artifact, "plan")
    plan_name = _get(plan if isinstance(plan, Mapping) else None, "mapping") if plan else None
    parts = ['<section class="card"><h2>Plan and participants</h2>']
    if isinstance(plan_name, Mapping):
        tournament_info = plan_name.get("tournament")
        if isinstance(tournament_info, Mapping):
            parts.append(
                '<dl class="keyvals">'
                f"<dt>Name</dt><dd>{_escaped(tournament_info.get('name'))}</dd>"
                f"<dt>Planned rounds</dt><dd>{_escaped(tournament_info.get('planned_rounds'))}"
                "</dd>"
                f"<dt>Ruleset</dt><dd>{_escaped(tournament_info.get('ruleset'))}</dd>"
                f"<dt>Default bye/forfeit spreads</dt><dd>"
                f"{_escaped(tournament_info.get('default_bye_spread'))} / "
                f"{_escaped(tournament_info.get('default_forfeit_spread'))}</dd>"
                f"<dt>Grouping</dt><dd>{_escaped(plan_name.get('grouping'))}</dd>"
                "</dl>"
            )
        parts.append(
            "<details><summary>Canonical plan mapping</summary>"
            f"<pre>{_pre_json(plan_name)}</pre></details>"
        )
    else:
        parts.append('<p class="small">No plan mapping is available.</p>')
    plan_digest_value = _get(plan if isinstance(plan, Mapping) else None, "digest")
    parts.append(f"<p><strong>Plan digest:</strong> <code>{_escaped(plan_digest_value)}</code></p>")
    resolved = _get(plan if isinstance(plan, Mapping) else None, "resolved")
    if isinstance(resolved, Mapping):
        schedule = resolved.get("schedule")
        if isinstance(schedule, list):
            schedule_rows: list[list[object]] = []
            for division_schedule in schedule:
                if not isinstance(division_schedule, Mapping):
                    continue
                division_key = division_schedule.get("division_key")
                rounds = division_schedule.get("rounds")
                if isinstance(rounds, list):
                    for policy in rounds:
                        if not isinstance(policy, Mapping):
                            continue
                        schedule_rows.append(
                            [
                                division_key,
                                policy.get("round_number"),
                                policy.get("strategy_identifier"),
                                policy.get("strategy_version"),
                                policy.get("as_of_round"),
                                policy.get("options"),
                            ]
                        )
            parts.append("<h3>Planned schedule defaults</h3>")
            parts.append(
                _table(
                    ["Division", "Round", "Strategy", "Version", "As-of round", "Options"],
                    schedule_rows,
                )
            )
    divisions = _get(artifact, "divisions")
    if isinstance(divisions, list) and divisions:
        for division in divisions:
            if not isinstance(division, Mapping):
                continue
            parts.append(
                f"<h3>Division: {_escaped(division.get('name'))} "
                f'<span class="small">key {_escaped(division.get("division_key"))}, '
                f"id {_escaped(division.get('division_id'))}</span></h3>"
            )
            players = division.get("players")
            player_rows: list[list[object]] = []
            if isinstance(players, list):
                for player in players:
                    if not isinstance(player, Mapping):
                        continue
                    player_rows.append(
                        [
                            player.get("display_number"),
                            player.get("name"),
                            player.get("player_key"),
                            player.get("player_id"),
                            player.get("wespa_id"),
                            player.get("rating"),
                            player.get("country"),
                            player.get("status"),
                        ]
                    )
            parts.append(
                _table(
                    [
                        "#",
                        "Player",
                        "Plan key",
                        "Player ID",
                        "WESPA ID",
                        "Rating",
                        "Country",
                        "Status",
                    ],
                    player_rows,
                )
            )
    else:
        parts.append('<p class="small">No division/player state was recorded.</p>')
    prepared = _get(artifact, "prepared_plan")
    effective = _get(artifact, "effective_plan")
    parts.append("<h3>Prepared and effective plan</h3>")
    if prepared is None:
        parts.append('<p class="small">No prepared-plan provenance recorded.</p>')
    else:
        parts.append(
            f"<p><strong>Prepared plan digest:</strong> "
            f"<code>{_escaped(_get(prepared if isinstance(prepared, Mapping) else None, 'digest'))}"
            "</code></p>"
            f"<details><summary>Prepared plan provenance</summary>"
            f"<pre>{_pre_json(prepared)}</pre></details>"
        )
    if effective is None:
        parts.append('<p class="small">No complete effective plan is available.</p>')
    else:
        effective_digest = _get(effective if isinstance(effective, Mapping) else None, "digest")
        parts.append(
            f"<p><strong>Effective plan digest:</strong> "
            f"<code>{_escaped(effective_digest)}</code></p>"
            f"<details><summary>Effective plan mapping</summary>"
            f"<pre>{_pre_json(effective)}</pre></details>"
        )
    missing = _get(artifact, "missing_schedule")
    if isinstance(missing, list) and missing:
        parts.append(f"<p><strong>Missing schedule entries:</strong> {_escaped(missing)}</p>")
    parts.append("</section>")
    return "".join(parts)


def _render_rounds(artifact: Mapping[str, object]) -> str:
    divisions = _get(artifact, "divisions")
    parts = ['<section class="card"><h2>Rounds, pairings, and results</h2>']
    if not isinstance(divisions, list) or not divisions:
        parts.append('<p class="small">No rounds were played.</p></section>')
        return "".join(parts)
    for division in divisions:
        if not isinstance(division, Mapping):
            continue
        parts.append(f"<h3>{_escaped(division.get('name'))}</h3>")
        rounds = division.get("rounds")
        if not isinstance(rounds, list) or not rounds:
            parts.append('<p class="small">No rounds recorded in this division.</p>')
            continue
        for round_ in rounds:
            if not isinstance(round_, Mapping):
                continue
            parts.append(
                f'<div class="round"><h4>Round {_escaped(round_.get("round_number"))} '
                f'<span class="badge neutral">{_escaped(round_.get("status"))}</span></h4>'
            )
            boards = round_.get("boards")
            board_rows: list[list[object]] = []
            if isinstance(boards, list):
                for board in boards:
                    if not isinstance(board, Mapping):
                        continue
                    outcome = board.get("outcome")
                    if isinstance(outcome, Mapping):
                        kind = outcome.get("kind")
                        if kind == "game":
                            outcome_text = f"game {outcome.get('score_1')}-{outcome.get('score_2')}"
                        else:
                            outcome_text = (
                                f"{kind}: bye={outcome.get('bye_player_id')} "
                                f"({outcome.get('bye_player_key')}) spreads "
                                f"{outcome.get('bye_spread')}/{outcome.get('forfeit_spread')}"
                            )
                    else:
                        outcome_text = "unresolved"
                    players = board.get("players")
                    keys = board.get("player_keys")
                    board_rows.append(
                        [
                            board.get("board_number"),
                            players,
                            keys,
                            board.get("first_player_id"),
                            board.get("first_player_key"),
                            outcome_text,
                        ]
                    )
            parts.append(
                _table(
                    ["Board", "Players", "Plan keys", "First player ID", "First key", "Outcome"],
                    board_rows,
                )
            )
            standalone = round_.get("standalone_outcomes")
            standalone_rows: list[list[object]] = []
            if isinstance(standalone, list):
                for item in standalone:
                    if isinstance(item, Mapping):
                        standalone_rows.append(
                            [
                                item.get("kind"),
                                item.get("player_id"),
                                item.get("player_key"),
                                item.get("spread"),
                            ]
                        )
            if standalone_rows:
                parts.append("<h5>Standalone byes / forfeits</h5>")
                parts.append(_table(["Kind", "Player ID", "Plan key", "Spread"], standalone_rows))
            provenance = round_.get("pairing_provenance")
            if isinstance(provenance, Mapping):
                parts.append(
                    "<p><strong>Pairing provenance:</strong> "
                    f"ruleset {_escaped(provenance.get('ruleset'))}, strategy "
                    f"{_escaped(provenance.get('strategy_identifier'))} v"
                    f"{_escaped(provenance.get('strategy_version'))}, seed "
                    f"{_escaped(provenance.get('seed'))}, input SHA-256 "
                    f"<code>{_escaped(provenance.get('input_snapshot_sha256'))}</code></p>"
                    "<details><summary>Pairing input snapshot</summary>"
                    f"<pre>{_pre_json(provenance.get('input_snapshot'))}</pre></details>"
                )
            else:
                parts.append('<p class="small">No pairing provenance recorded.</p>')
            parts.append("</div>")
    parts.append("</section>")
    return "".join(parts)


def _render_standings(artifact: Mapping[str, object]) -> str:
    sections = _get(artifact, "standings")
    parts = ['<section class="card"><h2>Standings</h2>']
    if not isinstance(sections, list) or not sections:
        parts.append('<p class="small">No standings were derived.</p></section>')
        return "".join(parts)
    for standings in sections:
        if not isinstance(standings, Mapping):
            continue
        parts.append(
            f"<h3>{_escaped(standings.get('division_name'))} "
            f'<span class="small">ruleset {_escaped(standings.get("ruleset"))}</span></h3>'
        )
        rows = standings.get("rows")
        table_rows: list[list[object]] = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                table_rows.append(
                    [
                        row.get("rank"),
                        row.get("display_number"),
                        row.get("player_name"),
                        row.get("player_key"),
                        row.get("player_status"),
                        row.get("wins"),
                        row.get("draws"),
                        row.get("losses"),
                        row.get("byes"),
                        row.get("forfeits"),
                        row.get("games_played"),
                        row.get("points"),
                        row.get("spread"),
                    ]
                )
        parts.append(
            _table(
                [
                    "Rank",
                    "#",
                    "Player",
                    "Plan key",
                    "Status",
                    "W",
                    "D",
                    "L",
                    "Byes",
                    "Forfeits",
                    "Games",
                    "Points",
                    "Spread",
                ],
                table_rows,
            )
        )
    errors = artifact.get("standings_errors")
    if isinstance(errors, list) and errors:
        parts.append("<h3>Standings derivation issues</h3>")
        parts.append(f"<pre>{_pre_json(errors)}</pre>")
    parts.append("</section>")
    return "".join(parts)


def _render_audit_and_provenance(artifact: Mapping[str, object]) -> str:
    parts = ['<section class="card"><h2>Reproducibility, proposals, and audit history</h2>']
    seeds = artifact.get("seeds")
    if isinstance(seeds, Mapping):
        parts.append("<h3>Seeds</h3>")
        pairing_seeds = seeds.get("pairing")
        if isinstance(pairing_seeds, list) and pairing_seeds:
            seed_rows = [
                [
                    item.get("division_key"),
                    item.get("round_number"),
                    item.get("strategy_identifier"),
                    item.get("strategy_version"),
                    item.get("seed"),
                    item.get("source"),
                ]
                for item in pairing_seeds
                if isinstance(item, Mapping)
            ]
            parts.append(
                _table(
                    ["Division", "Round", "Strategy", "Version", "Seed", "Source"],
                    seed_rows,
                )
            )
        else:
            parts.append('<p class="small">No pairing seeds were used.</p>')
        dummy_results = seeds.get("dummy_results")
        if isinstance(dummy_results, list) and dummy_results:
            dummy_rows = [
                [
                    item.get("division_key"),
                    item.get("round_number"),
                    item.get("board_number"),
                    item.get("player_1_id"),
                    item.get("player_2_id"),
                    item.get("derived_seed"),
                    item.get("rating_influence"),
                ]
                for item in dummy_results
                if isinstance(item, Mapping)
            ]
            parts.append("<h4>Derived dummy-result seeds</h4>")
            parts.append(
                _table(
                    ["Division", "Round", "Board", "Player 1", "Player 2", "Seed", "Influence"],
                    dummy_rows,
                )
            )
    recorded = artifact.get("recorded_results")
    if isinstance(recorded, list) and recorded:
        parts.append("<h3>Recorded game results</h3>")
        result_rows = [
            [
                item.get("division_key"),
                item.get("round_number"),
                item.get("board_number"),
                item.get("player_1_key") or item.get("player_1_id"),
                item.get("player_2_key") or item.get("player_2_id"),
                f"{item.get('score_1')}-{item.get('score_2')}",
                item.get("source"),
                item.get("seed"),
            ]
            for item in recorded
            if isinstance(item, Mapping)
        ]
        parts.append(
            _table(
                ["Division", "Round", "Board", "Player 1", "Player 2", "Score", "Source", "Seed"],
                result_rows,
            )
        )
    schedule = artifact.get("schedule")
    if isinstance(schedule, list) and schedule:
        parts.append("<h3>Persisted pairing schedule defaults</h3>")
        parts.append(f"<pre>{_pre_json(schedule)}</pre>")
    proposals = artifact.get("executed_proposals")
    if isinstance(proposals, list):
        parts.append("<h3>Executed proposals</h3>")
        proposal_rows = [
            [
                item.get("proposal_id"),
                item.get("operation"),
                item.get("state_version"),
                item.get("confirmation_policy"),
            ]
            for item in proposals
            if isinstance(item, Mapping)
        ]
        parts.append(
            _table(
                ["Proposal", "Operation", "Version", "Confirmation policy"],
                proposal_rows,
            )
        )
    audit = artifact.get("audit_history")
    if isinstance(audit, list):
        parts.append("<h3>Audit history</h3>")
        audit_rows = [
            [
                entry.get("version"),
                entry.get("timestamp"),
                entry.get("operation"),
                _get(entry, "actor", "identifier"),
                entry.get("source"),
                entry.get("details"),
            ]
            for entry in audit
            if isinstance(entry, Mapping)
        ]
        parts.append(
            _table(
                ["Version", "Timestamp (UTC)", "Operation", "Actor", "Source", "Details"],
                audit_rows,
            )
        )
    parts.append("</section>")
    return "".join(parts)


def _render_failures_and_invariants(artifact: Mapping[str, object]) -> str:
    parts = ['<section class="card"><h2>Diagnostics, failures, and invariants</h2>']
    failures = artifact.get("failures")
    if isinstance(failures, list) and failures:
        for failure in failures:
            if not isinstance(failure, Mapping):
                continue
            parts.append(
                '<div class="failure">'
                f"<p><strong>{_escaped(failure.get('phase'))}</strong> / "
                f"<code>{_escaped(failure.get('operation'))}</code> "
                f"at division {_escaped(failure.get('division_key'))}, round "
                f"{_escaped(failure.get('round_number'))}, board "
                f"{_escaped(failure.get('board_number'))} "
                f"(master seed {_escaped(failure.get('master_seed'))}, "
                f"seed {_escaped(failure.get('seed'))})</p>"
                f"<p>{_escaped(failure.get('message'))}</p>"
                f"<details><summary>Structured failure and diagnostics</summary>"
                f"<pre>{_pre_json(failure)}</pre></details>"
                "</div>"
            )
    else:
        parts.append('<p class="small">No failures were recorded.</p>')
    diagnostics = artifact.get("pairing_diagnostics")
    if isinstance(diagnostics, list) and diagnostics:
        parts.append("<h3>Pairing diagnostics</h3>")
        diagnostic_rows = [
            [
                item.get("failure_index"),
                item.get("phase"),
                item.get("operation"),
                item.get("division_key"),
                item.get("round_number"),
                item.get("board_number"),
                item.get("code"),
                item.get("message"),
                item.get("context"),
            ]
            for item in diagnostics
            if isinstance(item, Mapping)
        ]
        parts.append(
            _table(
                [
                    "Failure",
                    "Phase",
                    "Operation",
                    "Division",
                    "Round",
                    "Board",
                    "Code",
                    "Message",
                    "Context",
                ],
                diagnostic_rows,
            )
        )
    invariants = artifact.get("invariants")
    parts.append("<h3>Invariant checks</h3>")
    if isinstance(invariants, Mapping):
        ok = invariants.get("ok")
        badge = "ok" if ok else "failed"
        parts.append(
            f'<p><span class="badge {badge}">{"OK" if ok else "VIOLATIONS"}</span> '
            f"({_escaped(invariants.get('violation_count'))} violation(s))</p>"
        )
        violations = invariants.get("violations")
        violation_rows: list[list[object]] = []
        if isinstance(violations, list):
            for violation in violations:
                if isinstance(violation, Mapping):
                    violation_rows.append(
                        [
                            violation.get("code"),
                            violation.get("message"),
                            violation.get("division_key"),
                            violation.get("round_number"),
                            violation.get("board_number"),
                            violation.get("context"),
                        ]
                    )
        if violation_rows:
            parts.append(
                _table(
                    ["Code", "Message", "Division", "Round", "Board", "Context"],
                    violation_rows,
                )
            )
    else:
        parts.append('<p class="small">No invariant results recorded.</p>')
    parts.append("</section>")
    return "".join(parts)


def render_run_html(artifact: Mapping[str, object]) -> str:
    """Render a self-contained HTML report from a built run artifact mapping."""

    status = artifact.get("status")
    ok = artifact.get("ok")
    badge_class = "ok" if ok else "failed"
    title = _get(artifact, "summary", "tournament_name")
    subtitle = _get(artifact, "summary", "plan_digest")
    body = "".join(
        [
            _render_summary(artifact),
            _render_plan(artifact),
            _render_rounds(artifact),
            _render_standings(artifact),
            _render_audit_and_provenance(artifact),
            _render_failures_and_invariants(artifact),
        ]
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Dornkirk simulation report: {html.escape(_text(title), quote=True)}</title>"
        f"<style>{_CSS}</style></head><body><main>"
        f"<h1>Dornkirk simulation report: {_escaped(title)}</h1>"
        f'<p class="subtitle">Status: <span class="badge {badge_class}">'
        f"{_escaped(status)}</span> · plan digest <code>{_escaped(subtitle)}</code></p>"
        f"{body}"
        '<p class="small">Generated by Dornkirk simulation artifacts. '
        "The SQLite tournament file in this directory was produced by the simulation "
        "runner through normal application and proposal operations.</p>"
        "</main></body></html>\n"
    )


def render_run_report_html(result: SimulationRunResult) -> str:
    """Build and render the self-contained ``report.html`` text for one result."""

    return render_run_html(build_run_artifact(result))


def prepare_output_directory(path: str | Path, *, label: str = "output directory") -> Path:
    """Validate and create a fresh output directory for artifacts.

    A non-existent path is created (including missing parents). An existing
    empty directory is accepted. An existing file, symlink, or non-empty
    directory raises :class:`ArtifactOutputError` without deleting or modifying
    anything inside it.
    """

    directory = Path(path)
    if directory.is_symlink():
        raise ArtifactOutputError(
            f"{label} path is a symlink and will not be written through: {directory}"
        )
    if directory.exists():
        if not directory.is_dir():
            raise ArtifactOutputError(f"{label} path exists and is not a directory: {directory}")
        try:
            has_entries = next(directory.iterdir(), None) is not None
        except OSError as exc:
            raise ArtifactOutputError(f"cannot inspect {label} {directory}: {exc}") from exc
        if has_entries:
            raise ArtifactOutputError(
                f"{label} is not empty and will not be overwritten: {directory}"
            )
        return directory
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ArtifactOutputError(f"cannot create {label} {directory}: {exc}") from exc
    return directory


@dataclasses.dataclass(frozen=True, slots=True)
class WrittenRunArtifacts:
    """Paths written for one run's JSON and HTML artifacts."""

    output_directory: Path
    run_json_path: Path
    report_html_path: Path


@dataclasses.dataclass(frozen=True, slots=True)
class SimulationArtifacts:
    """Result and file paths for one simulation run written to an output directory."""

    result: SimulationRunResult
    output_directory: Path
    database_path: Path | None
    run_json_path: Path
    report_html_path: Path


def write_run_artifacts(
    result: SimulationRunResult,
    output_directory: str | Path,
    *,
    database_path: str | Path | None = None,
) -> WrittenRunArtifacts:
    """Write ``run.json`` and ``report.html`` for an already-produced run result.

    This helper never creates or modifies a tournament database. The database is
    produced separately by the simulation runner (normally at
    ``output_directory/tournament.db``). Existing ``run.json`` or ``report.html``
    files are refused rather than overwritten; the directory itself may already
    contain the runner's database.
    """

    directory = Path(output_directory)
    if directory.exists() and (not directory.is_dir() or directory.is_symlink()):
        raise ArtifactOutputError(f"output path is not a directory: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / RUN_ARTIFACT_JSON_FILENAME
    html_path = directory / RUN_ARTIFACT_HTML_FILENAME
    for target in (json_path, html_path):
        if target.exists():
            raise ArtifactOutputError(f"refusing to overwrite existing artifact: {target}")
    del database_path  # Documented parameter for callers; DB is runner-owned.
    artifact = build_run_artifact(result)
    json_text = run_artifact_to_json(artifact)
    html_text = render_run_html(artifact)
    json_path.write_text(json_text, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")
    return WrittenRunArtifacts(
        output_directory=directory,
        run_json_path=json_path,
        report_html_path=html_path,
    )


def run_simulation_to_artifacts(
    plan: TournamentPlan,
    scenario: SimulationScenario,
    output_directory: str | Path,
) -> SimulationArtifacts:
    """Run one simulation into a fresh output directory and write DB/JSON/HTML.

    The output directory must not exist or must be an existing empty directory;
    non-empty existing paths are refused before any run or write. The runner
    creates ``tournament.db`` through the normal SQLite repository; this function
    only writes ``run.json`` and ``report.html``. Failed simulation runs still
    produce JSON/HTML evidence and a valid SQLite file (empty/partial) when the
    runner could create the database.
    """

    directory = prepare_output_directory(output_directory)
    database_path = directory / TOURNAMENT_DATABASE_FILENAME
    result = run_simulation(plan, scenario, database_path=database_path)
    written = write_run_artifacts(
        result,
        directory,
        database_path=database_path if database_path.exists() else None,
    )
    return SimulationArtifacts(
        result=result,
        output_directory=directory,
        database_path=database_path if database_path.exists() else None,
        run_json_path=written.run_json_path,
        report_html_path=written.report_html_path,
    )


__all__ = [
    "BATCH_ARTIFACT_HTML_FILENAME",
    "BATCH_ARTIFACT_JSON_FILENAME",
    "BATCH_ARTIFACT_SCHEMA_VERSION",
    "RUN_ARTIFACT_HTML_FILENAME",
    "RUN_ARTIFACT_JSON_FILENAME",
    "RUN_ARTIFACT_SCHEMA_VERSION",
    "SIMULATION_RUNNER_VERSION",
    "TOURNAMENT_DATABASE_FILENAME",
    "SimulationArtifacts",
    "WrittenRunArtifacts",
    "artifact_json_value",
    "build_run_artifact",
    "diagnostic_to_mapping",
    "failure_to_mapping",
    "prepare_output_directory",
    "render_run_html",
    "render_run_report_html",
    "run_artifact_to_json",
    "run_simulation_to_artifacts",
    "serialize_run_json",
    "write_run_artifacts",
]
