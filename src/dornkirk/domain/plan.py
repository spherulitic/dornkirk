"""Frozen tournament-plan provenance and pairing-schedule value objects."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from dornkirk.domain.errors import InvalidValueError
from dornkirk.domain.ids import DivisionId, PlayerId

_HEX_DIGITS = frozenset("0123456789abcdef")
SCHEDULE_POLICY_WRAPPER_KEY = "$dornkirk_schedule_policy"
SCHEDULE_POLICY_WRAPPER_VERSION = 1


def _strict_json_object(raw: str, field_name: str) -> dict[str, object]:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidValueError(field_name, "must be a non-empty JSON object string")

    def reject_constant(value: str) -> object:
        raise ValueError(f"non-finite JSON number '{value}' is not allowed")

    try:
        parsed = json.loads(raw, parse_constant=reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise InvalidValueError(field_name, f"must be valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise InvalidValueError(field_name, "must contain a JSON object")
    return parsed


def canonical_json_object(raw: str, field_name: str = "options_json") -> str:
    """Validate a JSON object string and return deterministic compact canonical JSON."""
    parsed = _strict_json_object(raw, field_name)

    def check_finite(value: object) -> None:
        if isinstance(value, float):
            if not math.isfinite(value):
                raise InvalidValueError(field_name, "option float values must be finite")
        elif isinstance(value, dict):
            for item in value.values():
                check_finite(item)
        elif isinstance(value, list):
            for item in value:
                check_finite(item)

    check_finite(parsed)
    return json.dumps(
        parsed,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _optional_as_of_round(value: object, field_name: str = "as_of_round") -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidValueError(field_name, "must be a non-negative integer or None")
    if value < 0:
        raise InvalidValueError(field_name, "must be a non-negative integer or None")
    return value


def encode_schedule_policy_options(options_json: str, as_of_round: int | None) -> str:
    """Encode policy options plus optional as-of metadata into one canonical JSON object.

    Policies without ``as_of_round`` keep the historical plain options-object
    representation. Policies with explicit as-of metadata are wrapped under the
    reserved :data:`SCHEDULE_POLICY_WRAPPER_KEY` key so schema version 4 storage
    needs no migration while existing plain rows remain readable.
    """

    canonical_options = canonical_json_object(options_json, "options_json")
    validated_as_of = _optional_as_of_round(as_of_round)
    if validated_as_of is None:
        return canonical_options
    wrapped = {
        SCHEDULE_POLICY_WRAPPER_KEY: {
            "version": SCHEDULE_POLICY_WRAPPER_VERSION,
            "as_of_round": validated_as_of,
            "options": json.loads(canonical_options),
        }
    }
    return json.dumps(
        wrapped,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def decode_schedule_policy_options(
    raw: str,
    field_name: str = "options_json",
) -> tuple[str, int | None]:
    """Decode canonical policy options JSON back into options JSON and as-of round."""

    canonical = canonical_json_object(raw, field_name)
    parsed = json.loads(canonical)
    if SCHEDULE_POLICY_WRAPPER_KEY not in parsed:
        return canonical, None
    if set(parsed) != {SCHEDULE_POLICY_WRAPPER_KEY}:
        raise InvalidValueError(field_name, "invalid schedule policy wrapper object")
    inner = parsed[SCHEDULE_POLICY_WRAPPER_KEY]
    if not isinstance(inner, dict):
        raise InvalidValueError(field_name, "schedule policy wrapper must be an object")
    if set(inner) != {"version", "as_of_round", "options"}:
        raise InvalidValueError(field_name, "schedule policy wrapper has invalid fields")
    version = inner.get("version")
    if isinstance(version, bool) or version != SCHEDULE_POLICY_WRAPPER_VERSION:
        raise InvalidValueError(
            field_name,
            f"unsupported schedule policy wrapper version {version!r}",
        )
    as_of_round = _optional_as_of_round(inner.get("as_of_round"), field_name)
    if as_of_round is None:
        raise InvalidValueError(field_name, "schedule policy wrapper requires as_of_round")
    options_value = inner.get("options")
    if not isinstance(options_value, dict):
        raise InvalidValueError(field_name, "schedule policy wrapper options must be an object")
    options_raw = json.dumps(
        options_value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return canonical_json_object(options_raw, field_name), as_of_round


def _nonblank(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise InvalidValueError(field_name, "must be a string")
    if not value.strip():
        raise InvalidValueError(field_name, "must not be empty")
    return value


def _freeze_id_mapping[IdT](
    value: object,
    field_name: str,
    id_type: type[IdT],
) -> Mapping[str, IdT]:
    if not isinstance(value, Mapping):
        raise InvalidValueError(field_name, "must be a mapping")
    frozen: dict[str, IdT] = {}
    seen_ids: set[IdT] = set()
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise InvalidValueError(field_name, "keys must be non-empty strings")
        if not isinstance(item, id_type):
            raise InvalidValueError(field_name, f"values must be {id_type.__name__} instances")
        if item in seen_ids:
            raise InvalidValueError(field_name, "mapped IDs must be unique")
        seen_ids.add(item)
        frozen[key] = item
    return MappingProxyType(dict(sorted(frozen.items())))


def _empty_id_mapping() -> Mapping[str, DivisionId]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class PreparedPlan:
    """Immutable provenance record of the plan used to prepare a tournament.

    ``canonical_json`` is the deterministic compact canonical plan JSON and
    ``digest`` must be its lowercase SHA-256 hex digest. The plan-local player and
    division key mappings remain valid even after setup removes or moves players
    or divisions; removed objects are intentionally not validated against the
    current roster.
    """

    plan_version: int
    canonical_json: str
    digest: str
    player_ids_by_key: Mapping[str, PlayerId]
    division_ids_by_key: Mapping[str, DivisionId] = field(default_factory=_empty_id_mapping)

    def __post_init__(self) -> None:
        if isinstance(self.plan_version, bool) or not isinstance(self.plan_version, int):
            raise InvalidValueError("plan_version", "must be a positive integer")
        if self.plan_version <= 0:
            raise InvalidValueError("plan_version", "must be a positive integer")
        parsed_plan = _strict_json_object(self.canonical_json, "canonical_json")
        if not isinstance(self.digest, str) or len(self.digest) != 64:
            raise InvalidValueError("digest", "must be a 64-character lowercase SHA-256 hex digest")
        if any(character not in _HEX_DIGITS for character in self.digest):
            raise InvalidValueError("digest", "must be a 64-character lowercase SHA-256 hex digest")
        expected = hashlib.sha256(self.canonical_json.encode("utf-8")).hexdigest()
        if self.digest != expected:
            raise InvalidValueError("digest", "must match the SHA-256 digest of canonical_json")
        players = _freeze_id_mapping(
            self.player_ids_by_key,
            "player_ids_by_key",
            PlayerId,
        )
        if not players:
            raise InvalidValueError("player_ids_by_key", "must map at least one plan player key")
        raw_players = parsed_plan.get("players")
        if isinstance(raw_players, list):
            plan_keys = {
                item.get("key")
                for item in raw_players
                if isinstance(item, dict) and isinstance(item.get("key"), str)
            }
            if plan_keys != set(players):
                raise InvalidValueError(
                    "player_ids_by_key",
                    "keys must match the canonical plan player keys",
                )
        object.__setattr__(self, "player_ids_by_key", players)
        object.__setattr__(
            self,
            "division_ids_by_key",
            _freeze_id_mapping(
                self.division_ids_by_key,
                "division_ids_by_key",
                DivisionId,
            ),
        )

    @classmethod
    def create(
        cls,
        *,
        plan_version: int,
        canonical_json: str,
        player_ids_by_key: Mapping[str, PlayerId],
        division_ids_by_key: Mapping[str, DivisionId] | None = None,
    ) -> PreparedPlan:
        """Build a provenance record computing its canonical JSON digest."""
        _strict_json_object(canonical_json, "canonical_json")
        return cls(
            plan_version=plan_version,
            canonical_json=canonical_json,
            digest=hashlib.sha256(canonical_json.encode("utf-8")).hexdigest(),
            player_ids_by_key=player_ids_by_key,
            division_ids_by_key=(
                MappingProxyType({}) if division_ids_by_key is None else division_ids_by_key
            ),
        )

    def __hash__(self) -> int:
        return hash(
            (
                self.plan_version,
                self.canonical_json,
                self.digest,
                tuple(sorted(self.player_ids_by_key.items())),
                tuple(sorted(self.division_ids_by_key.items())),
            )
        )


# Alternative descriptive alias kept for callers that prefer the record name.
TournamentPlanRecord = PreparedPlan


@dataclass(frozen=True, slots=True)
class RoundPairingPolicy:
    """Canonical default pairing policy for one division round.

    ``options_json`` remains the canonical strategy-options object and
    ``as_of_round`` carries optional explicit as-of metadata. Storage encodes
    both into the existing ``pairing_schedule.options_json`` column using a
    canonical wrapper only when ``as_of_round`` is present, preserving schema
    version 4 and all existing plain rows.
    """

    round_number: int
    strategy_identifier: str
    strategy_version: str
    options_json: str
    as_of_round: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.round_number, bool) or not isinstance(self.round_number, int):
            raise InvalidValueError("round_number", "must be a positive integer")
        if self.round_number <= 0:
            raise InvalidValueError("round_number", "must be a positive integer")
        object.__setattr__(
            self,
            "strategy_identifier",
            _nonblank(self.strategy_identifier, "strategy_identifier"),
        )
        object.__setattr__(
            self,
            "strategy_version",
            _nonblank(self.strategy_version, "strategy_version"),
        )
        object.__setattr__(
            self,
            "options_json",
            canonical_json_object(self.options_json, "options_json"),
        )
        object.__setattr__(
            self,
            "as_of_round",
            _optional_as_of_round(self.as_of_round),
        )


@dataclass(frozen=True, slots=True)
class DivisionPairingSchedule:
    """Ordered per-round pairing schedule defaults for one division."""

    division_id: DivisionId
    rounds: tuple[RoundPairingPolicy, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.division_id, DivisionId):
            raise InvalidValueError("division_id", "must be a DivisionId")
        policies = tuple(self.rounds)
        seen_rounds: set[int] = set()
        for policy in policies:
            if not isinstance(policy, RoundPairingPolicy):
                raise InvalidValueError(
                    "rounds",
                    "rounds must contain RoundPairingPolicy entries",
                )
            if policy.round_number in seen_rounds:
                raise InvalidValueError(
                    "rounds",
                    f"round {policy.round_number} appears more than once for division "
                    f"{self.division_id}",
                )
            seen_rounds.add(policy.round_number)
        object.__setattr__(
            self, "rounds", tuple(sorted(policies, key=lambda item: item.round_number))
        )

    def policy_for(self, round_number: int) -> RoundPairingPolicy | None:
        """Return the policy for ``round_number`` when configured."""
        for policy in self.rounds:
            if policy.round_number == round_number:
                return policy
        return None
