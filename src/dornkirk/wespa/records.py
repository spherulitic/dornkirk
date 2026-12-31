"""WESPA player and interchange value objects."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass


def _clean_text(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field} must not be empty")
    return cleaned


def _clean_optional_text(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    return _clean_text(value, field)


@dataclass(frozen=True, slots=True)
class WespaPlayerRecord:
    """One player as returned by the public WESPA player directory."""

    player_id: str
    name: str
    country: str | None
    rating: int | None
    source_url: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "player_id", _clean_text(self.player_id, "WESPA player id"))
        object.__setattr__(self, "name", _clean_text(self.name, "WESPA player name"))
        object.__setattr__(self, "country", _clean_optional_text(self.country, "WESPA country"))
        if self.rating is not None:
            if isinstance(self.rating, bool) or not isinstance(self.rating, int):
                raise ValueError("WESPA rating must be an integer or None")
            if self.rating < 0:
                raise ValueError("WESPA rating must not be negative")
        object.__setattr__(self, "source_url", _clean_text(self.source_url, "WESPA source URL"))

    def snapshot_digest(self) -> str:
        """Return a deterministic digest of the imported player fields."""

        payload = {
            "country": self.country,
            "name": self.name,
            "player_id": self.player_id,
            "rating": self.rating,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
