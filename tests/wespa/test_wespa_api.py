from __future__ import annotations

import pytest

from dornkirk.wespa import WespaApiClient, WespaApiError, WespaPlayerRecord


def test_lookup_player_uses_v2_endpoint_and_normalizes_record() -> None:
    requested: list[str] = []

    def fetch(url: str) -> object:
        requested.append(url)
        return {
            "playerid": 3039,
            "name": "Zachary Dang",
            "country": "USA",
            "cswrating": "1777",
        }

    client = WespaApiClient(base_url="https://wespa-api.example/", fetch_json=fetch)
    record = client.lookup_player(3039)
    assert requested == ["https://wespa-api.example/v2/player/3039"]
    assert record == WespaPlayerRecord(
        "3039",
        "Zachary Dang",
        "USA",
        1777,
        "https://wespa-api.example/v2/player/3039",
    )
    assert record.snapshot_digest() == record.snapshot_digest()
    assert len(record.snapshot_digest()) == 64


def test_search_returns_sorted_candidates_and_never_selects_one() -> None:
    requested: list[str] = []

    def fetch(url: str) -> object:
        requested.append(url)
        return {
            "players": [
                {"playerid": 20, "name": "alice zed", "country": "NZL", "cswrating": 1600},
                {"playerid": 10, "name": "Alice Example", "country": None, "cswrating": None},
            ]
        }

    client = WespaApiClient(fetch_json=fetch)
    records = client.search_players("Alice Example")
    assert len(requested) == 1
    assert "search=Alice+Example" in requested[0]
    assert [record.player_id for record in records] == ["10", "20"]
    assert records[0].country is None
    assert records[0].rating is None


def test_lookup_rejects_bad_id_and_malformed_responses() -> None:
    client = WespaApiClient(fetch_json=lambda _url: {"not": "a player"})
    with pytest.raises(ValueError):
        client.lookup_player("not-a-number")
    with pytest.raises(WespaApiError):
        client.lookup_player(3039)

    def bad_search(_url: str) -> object:
        return {"players": "wrong"}

    with pytest.raises(WespaApiError):
        WespaApiClient(fetch_json=bad_search).search_players("Alice")
