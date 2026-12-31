"""WESPA-first player registration workflows used by setup entry points.

The deterministic engine still owns player creation and validation state. This
module coordinates read-only WESPA directory lookups with those application
operations and keeps the fallback explicit: unresolved players are added as
unverified, and the tournament start gate requires each one to be verified or
explicitly confirmed new later.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from dornkirk.application.audit import RequestContext
from dornkirk.application.protocols import Clock, SystemClock
from dornkirk.application.service import TournamentService
from dornkirk.domain import (
    DivisionId,
    PlayerDetails,
    PlayerId,
    PlayerNotFoundError,
    Tournament,
    TournamentNotInSetupError,
    TournamentStatus,
    WespaValidation,
    WespaValidationStatus,
)
from dornkirk.wespa import WespaApiError, WespaPlayerRecord

MAX_DISAMBIGUATION_CANDIDATES = 5


def build_default_wespa_directory() -> PlayerDirectory:
    """Build the production read-only WESPA directory adapter."""

    from dornkirk.wespa import WespaApiClient

    return WespaApiClient()


class PlayerDirectory(Protocol):
    """Read-only WESPA player-directory boundary used by registration."""

    def lookup_player(self, player_id: str | int) -> WespaPlayerRecord: ...

    def search_players(self, name: str) -> tuple[WespaPlayerRecord, ...]: ...


@dataclass(frozen=True, slots=True)
class PlayerRegistrationRequest:
    """One player to register during tournament setup."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None
    display_number: int | None = None


@dataclass(frozen=True, slots=True)
class WespaResolution:
    """Result of attempting to resolve one player against the WESPA directory."""

    requested_name: str
    explicit_wespa_id: str | None = None
    record: WespaPlayerRecord | None = None
    candidates: tuple[WespaPlayerRecord, ...] = ()
    note: str | None = None
    error: str | None = None
    api_unavailable: bool = False
    retrieved_at: datetime | None = None

    @property
    def resolved(self) -> bool:
        """Whether an exact WESPA record is ready to import."""

        return self.record is not None


@dataclass(frozen=True, slots=True)
class RegisteredPlayer:
    """Outcome for one player added during setup."""

    player_id: PlayerId
    display_number: int
    name: str
    wespa_id: str | None
    rating: int | None
    country: str | None
    validation_status: WespaValidationStatus
    candidates: tuple[WespaPlayerRecord, ...] = ()
    note: str | None = None
    lookup_error: str | None = None


@dataclass(frozen=True, slots=True)
class PlayerRegistrationOutcome:
    """Tournament snapshot and per-player results after a setup registration."""

    tournament: Tournament
    players: tuple[RegisteredPlayer, ...]
    api_unavailable: bool = False

    @property
    def verified_count(self) -> int:
        return sum(
            player.validation_status is WespaValidationStatus.VERIFIED for player in self.players
        )

    @property
    def unverified_names(self) -> tuple[str, ...]:
        return tuple(
            player.name
            for player in self.players
            if player.validation_status is WespaValidationStatus.UNVERIFIED
        )


@dataclass(frozen=True, slots=True)
class PlayerVerificationOutcome:
    """Result of trying to verify an existing setup-stage player."""

    tournament: Tournament
    player_id: PlayerId
    resolution: WespaResolution

    @property
    def verified(self) -> bool:
        return self.resolution.resolved


def _normalize_name(name: str) -> str:
    normalized = unicodedata.normalize("NFC", name).strip()
    return " ".join(normalized.split()).casefold()


def _exact_name_matches(
    requested_name: str, candidates: Sequence[WespaPlayerRecord]
) -> tuple[WespaPlayerRecord, ...]:
    target = _normalize_name(requested_name)
    return tuple(candidate for candidate in candidates if _normalize_name(candidate.name) == target)


def _partial_name_matches(
    requested_name: str, candidates: Sequence[WespaPlayerRecord]
) -> tuple[WespaPlayerRecord, ...]:
    target = _normalize_name(requested_name)
    if not target:
        return ()
    target_tokens = target.split()
    return tuple(
        candidate
        for candidate in candidates
        if target in _normalize_name(candidate.name)
        or all(token in _normalize_name(candidate.name) for token in target_tokens)
    )


def _is_outage(error: WespaApiError) -> bool:
    return error.status is None or error.status == 429 or error.status >= 500


def _error_text(error: Exception) -> str:
    message = str(error).strip()
    return message or type(error).__name__


def _unresolved(
    request: PlayerRegistrationRequest,
    *,
    error: str | None = None,
    note: str | None = None,
    candidates: tuple[WespaPlayerRecord, ...] = (),
    api_unavailable: bool = False,
) -> WespaResolution:
    return WespaResolution(
        requested_name=request.name,
        explicit_wespa_id=request.wespa_id,
        candidates=candidates,
        note=note,
        error=error,
        api_unavailable=api_unavailable,
    )


def resolve_wespa_player(
    directory: PlayerDirectory | None,
    request: PlayerRegistrationRequest,
    *,
    clock: Clock | None = None,
) -> WespaResolution:
    """Resolve a player without guessing between multiple WESPA candidates."""

    source_clock: Clock = SystemClock() if clock is None else clock
    if directory is None:
        return _unresolved(
            request,
            error="WESPA player directory is not configured.",
            api_unavailable=True,
        )

    cleaned_name = request.name.strip()
    cleaned_id = None if request.wespa_id is None else request.wespa_id.strip()
    if cleaned_id:
        try:
            record = directory.lookup_player(cleaned_id)
        except ValueError as exc:
            return _unresolved(request, error=_error_text(exc))
        except WespaApiError as exc:
            return _unresolved(
                request,
                error=_error_text(exc),
                api_unavailable=_is_outage(exc),
            )
        return WespaResolution(
            requested_name=cleaned_name,
            explicit_wespa_id=cleaned_id,
            record=record,
            retrieved_at=source_clock.now(),
        )

    try:
        candidates = directory.search_players(cleaned_name)
    except ValueError as exc:
        return _unresolved(request, error=_error_text(exc))
    except WespaApiError as exc:
        return _unresolved(
            request,
            error=_error_text(exc),
            api_unavailable=_is_outage(exc),
        )
    except OSError as exc:
        return _unresolved(
            request,
            error=_error_text(exc),
            api_unavailable=True,
        )

    exact = _exact_name_matches(cleaned_name, candidates)
    selected: WespaPlayerRecord | None = None
    selection_candidates: tuple[WespaPlayerRecord, ...] = ()
    note: str | None = None
    if len(exact) == 1:
        selected = exact[0]
    elif len(exact) > 1:
        selection_candidates = exact
        if len(exact) > MAX_DISAMBIGUATION_CANDIDATES:
            note = (
                f"Too many exact WESPA name matches ({len(exact)}); refine the name "
                "or supply a WESPA ID."
            )
            selection_candidates = ()
        else:
            note = "Multiple exact WESPA name matches; candidate selection is required."
        return _unresolved(request, candidates=selection_candidates, note=note)
    else:
        partial = _partial_name_matches(cleaned_name, candidates)
        if len(partial) == 1:
            selected = partial[0]
        elif len(partial) > MAX_DISAMBIGUATION_CANDIDATES:
            return _unresolved(
                request,
                note=(
                    f"Too many partial WESPA name matches ({len(partial)}); refine the "
                    "name or supply a WESPA ID."
                ),
            )
        elif partial:
            return _unresolved(
                request,
                candidates=partial,
                note=("Multiple partial WESPA name matches; candidate selection is required."),
            )
        else:
            return _unresolved(
                request,
                note="No WESPA name match; check the name or supply a WESPA ID.",
            )

    if selected is None:
        raise AssertionError("selected candidate is missing")
    try:
        record = directory.lookup_player(selected.player_id)
    except ValueError as exc:
        return _unresolved(
            request,
            candidates=selection_candidates,
            error=_error_text(exc),
        )
    except WespaApiError as exc:
        return _unresolved(
            request,
            candidates=selection_candidates,
            error=_error_text(exc),
            api_unavailable=_is_outage(exc),
        )
    resolved_note = "Matched unique partial WESPA name candidate." if not exact else None
    return WespaResolution(
        requested_name=cleaned_name,
        record=record,
        candidates=candidates,
        note=resolved_note,
        retrieved_at=source_clock.now(),
    )


def resolve_wespa_players(
    directory: PlayerDirectory | None,
    requests: Sequence[PlayerRegistrationRequest],
    *,
    clock: Clock | None = None,
) -> tuple[WespaResolution, ...]:
    """Resolve a roster while short-circuiting repeated calls during an outage."""

    source_clock: Clock = SystemClock() if clock is None else clock
    resolutions: list[WespaResolution] = []
    unavailable = False
    for request in requests:
        if unavailable:
            resolutions.append(
                _unresolved(
                    request,
                    error="WESPA lookup skipped after an earlier outage.",
                    api_unavailable=True,
                )
            )
            continue
        resolution = resolve_wespa_player(directory, request, clock=source_clock)
        unavailable = resolution.api_unavailable
        resolutions.append(resolution)
    return tuple(resolutions)


def _fallback_details(request: PlayerRegistrationRequest) -> PlayerDetails:
    return PlayerDetails(
        name=request.name,
        wespa_id=request.wespa_id,
        rating=request.rating,
        country=request.country,
        wespa_validation=WespaValidation(status=WespaValidationStatus.UNVERIFIED),
    )


def add_registered_players(
    service: TournamentService,
    division_id: DivisionId,
    requests: Sequence[PlayerRegistrationRequest],
    resolutions: Sequence[WespaResolution],
    *,
    context: RequestContext,
) -> PlayerRegistrationOutcome:
    """Add setup-stage players using verified records or explicit unverified fallback."""

    if len(requests) != len(resolutions):
        raise ValueError("requests and resolutions must have the same length")
    current = service.get_tournament()
    if current.status is not TournamentStatus.SETUP:
        raise TournamentNotInSetupError("add a player", current.status.value)

    registered: list[RegisteredPlayer] = []
    available = True
    for request, resolution in zip(requests, resolutions, strict=True):
        available = available and not resolution.api_unavailable
        known_ids = {player.id for division in current.divisions for player in division.players}
        if resolution.record is not None and resolution.retrieved_at is not None:
            current = service.add_wespa_player(
                division_id,
                resolution.record,
                context=context,
                retrieved_at=resolution.retrieved_at,
                display_number=request.display_number,
            )
        else:
            current = service.add_player(
                division_id,
                _fallback_details(request),
                context=context,
                display_number=request.display_number,
            )
        added = [
            player
            for division in current.divisions
            for player in division.players
            if player.id not in known_ids
        ]
        if len(added) != 1:
            raise RuntimeError("player add did not produce exactly one new player")
        player = added[0]
        registered.append(
            RegisteredPlayer(
                player_id=player.id,
                display_number=player.display_number,
                name=player.details.name,
                wespa_id=player.details.wespa_id,
                rating=player.details.rating,
                country=player.details.country,
                validation_status=player.details.wespa_validation.status,
                candidates=resolution.candidates,
                note=resolution.note,
                lookup_error=resolution.error,
            )
        )
    return PlayerRegistrationOutcome(
        tournament=current,
        players=tuple(registered),
        api_unavailable=not available,
    )


def verify_registered_player(
    service: TournamentService,
    player_id: PlayerId,
    directory: PlayerDirectory | None,
    *,
    context: RequestContext,
    wespa_id: str | None = None,
    clock: Clock | None = None,
) -> PlayerVerificationOutcome:
    """Resolve and verify one existing setup-stage player, or report no match."""

    current = service.get_tournament()
    if current.status is not TournamentStatus.SETUP:
        raise TournamentNotInSetupError("verify a player", current.status.value)
    player = next(
        (
            candidate
            for division in current.divisions
            for candidate in division.players
            if candidate.id == player_id
        ),
        None,
    )
    if player is None:
        raise PlayerNotFoundError(player_id)
    request = PlayerRegistrationRequest(
        name=player.details.name,
        wespa_id=player.details.wespa_id if wespa_id is None else wespa_id,
        rating=player.details.rating,
        country=player.details.country,
        display_number=player.display_number,
    )
    resolution = resolve_wespa_player(directory, request, clock=clock)
    if resolution.record is not None and resolution.retrieved_at is not None:
        current = service.apply_wespa_player_record(
            player_id,
            resolution.record,
            context=context,
            retrieved_at=resolution.retrieved_at,
        )
    return PlayerVerificationOutcome(
        tournament=current,
        player_id=player_id,
        resolution=resolution,
    )
