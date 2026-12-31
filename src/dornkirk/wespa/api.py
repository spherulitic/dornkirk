"""Read-only adapter for the public WESPA player data API.

The adapter uses only the standard library, sends no credentials, and never writes to
the remote service. Network access is injectable so tests and offline workflows can
supply deterministic responses.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, cast

from dornkirk.wespa.records import WespaPlayerRecord

DEFAULT_WESPA_API_BASE_URL = "https://wespa-api.xerafin.net"

type JsonFetcher = Callable[[str], object]


class WespaApiError(Exception):
    """A failed or malformed WESPA player-directory response."""

    def __init__(self, message: str, *, url: str, status: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status = status


def _default_fetch(url: str) -> object:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "dornkirk"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = response.read()
    return json.loads(payload.decode("utf-8"))


def _require_object(value: object, *, url: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WespaApiError("WESPA API returned a non-object JSON response", url=url)
    return cast(dict[str, Any], value)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    stripped = value.strip()
    return stripped or None


def _optional_rating(value: object) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("rating is boolean")
    if isinstance(value, int):
        rating = value
    elif isinstance(value, str):
        rating = int(value.strip())
    else:
        raise ValueError("rating is not an integer")
    if rating < 0:
        raise ValueError("rating is negative")
    return rating


def _record_from_payload(payload: dict[str, Any], *, source_url: str) -> WespaPlayerRecord:
    try:
        raw_id = payload.get("playerid")
        raw_name = payload.get("name")
        if raw_id is None or not isinstance(raw_name, str):
            raise ValueError("missing playerid or name")
        return WespaPlayerRecord(
            player_id=str(raw_id),
            name=raw_name,
            country=_optional_text(payload.get("country")),
            rating=_optional_rating(payload.get("cswrating")),
            source_url=source_url,
        )
    except (TypeError, ValueError) as exc:
        raise WespaApiError(
            f"WESPA API returned an invalid player record: {exc}", url=source_url
        ) from exc


class WespaApiClient:
    """Lookup and search players through the public WESPA data API."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_WESPA_API_BASE_URL,
        fetch_json: JsonFetcher | None = None,
    ) -> None:
        cleaned = base_url.rstrip("/")
        if not cleaned:
            raise ValueError("base_url must not be empty")
        self._base_url = cleaned
        self._fetch_json = _default_fetch if fetch_json is None else fetch_json

    @property
    def base_url(self) -> str:
        return self._base_url

    def _get(self, url: str) -> object:
        try:
            return self._fetch_json(url)
        except urllib.error.HTTPError as exc:
            raise WespaApiError(
                f"WESPA API request failed with HTTP {exc.code}",
                url=url,
                status=exc.code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise WespaApiError(f"WESPA API request failed: {exc}", url=url) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WespaApiError("WESPA API returned invalid JSON", url=url) from exc

    def lookup_player(self, player_id: str | int) -> WespaPlayerRecord:
        """Look up one exact WESPA player id through the v2 profile endpoint."""

        cleaned_id = str(player_id).strip()
        if not cleaned_id.isdigit():
            raise ValueError("WESPA player id must be numeric")
        url = f"{self._base_url}/v2/player/{cleaned_id}"
        payload = _require_object(self._get(url), url=url)
        return _record_from_payload(payload, source_url=url)

    def search_players(self, name: str) -> tuple[WespaPlayerRecord, ...]:
        """Search by name and return deterministic, explicitly selectable candidates.

        The adapter never chooses a candidate for the operator. Exact and fuzzy
        matches are returned together; callers must present or resolve them.
        """

        cleaned = name.strip()
        if not cleaned:
            raise ValueError("player name search must not be empty")
        query = urllib.parse.urlencode({"search": cleaned})
        url = f"{self._base_url}/players.php?{query}"
        payload = _require_object(self._get(url), url=url)
        raw_players = payload.get("players")
        if not isinstance(raw_players, list):
            raise WespaApiError("WESPA API search response has no players list", url=url)
        records: list[WespaPlayerRecord] = []
        for raw in raw_players:
            if not isinstance(raw, dict):
                raise WespaApiError("WESPA API search contained a non-object player", url=url)
            records.append(_record_from_payload(cast(dict[str, Any], raw), source_url=url))
        return tuple(sorted(records, key=lambda record: (record.name.casefold(), record.player_id)))
