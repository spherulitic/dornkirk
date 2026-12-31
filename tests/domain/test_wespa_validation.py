from __future__ import annotations

from datetime import UTC, datetime

import pytest

from dornkirk.domain import (
    InvalidValueError,
    PlayerDetails,
    WespaValidation,
    WespaValidationStatus,
)


def test_wespa_validation_states_enforce_metadata_and_identity() -> None:
    unverified = WespaValidation()
    assert unverified.status is WespaValidationStatus.UNVERIFIED

    with pytest.raises(InvalidValueError):
        WespaValidation(
            status=WespaValidationStatus.VERIFIED,
            source_url="https://example.test/player/1",
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(InvalidValueError):
        WespaValidation(
            status=WespaValidationStatus.VERIFIED,
            source_url="https://example.test/player/1",
            retrieved_at=datetime(2026, 1, 1),
            snapshot_digest="0" * 64,
        )
    with pytest.raises(InvalidValueError):
        WespaValidation(
            status=WespaValidationStatus.CONFIRMED_NEW,
            source_url="https://example.test/player/1",
        )

    verified = WespaValidation(
        status=WespaValidationStatus.VERIFIED,
        source_url="https://example.test/player/1",
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        snapshot_digest="A" * 64,
    )
    assert verified.snapshot_digest == "a" * 64
    details = PlayerDetails("Alice", "1", 1800, "USA", verified)
    assert details.wespa_validation.status is WespaValidationStatus.VERIFIED

    with pytest.raises(InvalidValueError):
        PlayerDetails(
            "Alice",
            None,
            1800,
            "USA",
            verified,
        )
    with pytest.raises(InvalidValueError):
        PlayerDetails(
            "Alice",
            "1",
            1800,
            "USA",
            WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW),
        )
