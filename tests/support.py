"""Shared test-only constructors for start-ready player details."""

from __future__ import annotations

from datetime import UTC, datetime

from dornkirk.domain import PlayerDetails, WespaValidation, WespaValidationStatus
from dornkirk.wespa import WespaApiError, WespaPlayerRecord

_RETRIEVED = datetime(2026, 1, 1, tzinfo=UTC)
_DIGEST = "0" * 64


def confirmed_player(
    name: str,
    wespa_id: str | None = None,
    rating: int | None = None,
    country: str | None = None,
) -> PlayerDetails:
    """Build player details that satisfy the setup start validation gate.

    Most workflow tests use placeholder roster data, so they intentionally mark a
    non-WESPA placeholder as confirmed-new and a WESPA-id placeholder as verified.
    Validation-specific tests construct unverified ``PlayerDetails`` directly.
    """

    if wespa_id is None:
        validation = WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW)
    else:
        validation = WespaValidation(
            status=WespaValidationStatus.VERIFIED,
            source_url=f"https://wespa-api.example/v2/player/{wespa_id.strip()}",
            retrieved_at=_RETRIEVED,
            snapshot_digest=_DIGEST,
        )
    return PlayerDetails(
        name=name,
        wespa_id=wespa_id,
        rating=rating,
        country=country,
        wespa_validation=validation,
    )


class FakePlayerDirectory:
    """Deterministic in-memory WESPA directory for registration tests."""

    def __init__(self, records: tuple[WespaPlayerRecord, ...] = ()) -> None:
        self.records = tuple(records)
        self.search_error: Exception | None = None
        self.lookup_errors: dict[str, Exception] = {}
        self.search_calls: list[str] = []
        self.lookup_calls: list[str] = []

    def search_players(self, name: str) -> tuple[WespaPlayerRecord, ...]:
        self.search_calls.append(name)
        if self.search_error is not None:
            raise self.search_error
        query = " ".join(name.casefold().split())
        return tuple(
            record
            for record in self.records
            if query in " ".join(record.name.casefold().split())
            or " ".join(record.name.casefold().split()) in query
        )

    def lookup_player(self, player_id: str | int) -> WespaPlayerRecord:
        cleaned = str(player_id).strip()
        self.lookup_calls.append(cleaned)
        error = self.lookup_errors.get(cleaned)
        if error is not None:
            raise error
        for record in self.records:
            if record.player_id == cleaned:
                return record
        raise WespaApiError(
            "WESPA API request failed with HTTP 404",
            url=f"https://wespa-api.example/v2/player/{cleaned}",
            status=404,
        )
