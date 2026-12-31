from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from dornkirk.application import (
    Actor,
    ChangeSource,
    InMemoryTournamentRepository,
    ManualBoard,
    ManualOptions,
    RequestContext,
    StrategyRef,
    TournamentService,
)
from dornkirk.domain import (
    DivisionId,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    Tournament,
    WespaValidation,
)
from dornkirk.wespa import (
    TouExportError,
    WespaPlayerRecord,
    build_tou_export,
)

HUMAN = RequestContext(Actor("director", "Director"), ChangeSource.HUMAN)
RETRIEVED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
EVENT_DATE = date(2026, 12, 31)


def _setup_service(
    *,
    player_names: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
    planned_rounds: int = 1,
    verified: bool = True,
) -> tuple[TournamentService, DivisionId, tuple[PlayerId, ...]]:
    service = TournamentService(InMemoryTournamentRepository())
    tournament = service.create_tournament(
        name="Club Night",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=planned_rounds,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in player_names:
        tournament = service.add_player(division_id, PlayerDetails(name), context=HUMAN)
    player_ids = tuple(player.id for player in tournament.divisions[0].players)
    if verified:
        for number, player_id in enumerate(player_ids, start=1):
            tournament = service.apply_wespa_player_record(
                player_id,
                WespaPlayerRecord(
                    str(number),
                    player_names[number - 1],
                    "USA",
                    1500 + number,
                    f"https://wespa-api.example/v2/player/{number}",
                ),
                context=HUMAN,
                retrieved_at=RETRIEVED,
            )
    return service, division_id, player_ids


def _pair_two_boards(
    service: TournamentService,
    division_id: DivisionId,
    player_ids: tuple[PlayerId, ...],
    *,
    first: tuple[PlayerId, PlayerId] | None = None,
) -> Tournament:
    service.create_round(division_id, context=HUMAN)
    p1, p2, p3, p4 = player_ids
    boards = (
        ManualBoard((p1, p2), first[0] if first else p1),
        ManualBoard((p3, p4), first[1] if first else p4),
    )
    return service.pair_round(
        division_id,
        1,
        StrategyRef("manual", "1"),
        ManualOptions(boards=boards),
        context=HUMAN,
    )


def _row(content: str, name: str) -> list[str]:
    for line in content.splitlines():
        if line.startswith(f"{name} "):
            return line.split()
    raise AssertionError(f"missing row for {name}")


def test_tou_encodes_games_byes_forfeits_and_orientation() -> None:
    service, division_id, player_ids = _setup_service()
    service.start_tournament(context=HUMAN)
    _pair_two_boards(service, division_id, player_ids)
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 450, 400, context=HUMAN)
    service.record_no_show(
        division_id,
        1,
        2,
        player_ids[3],
        context=HUMAN,
        bye_spread=40,
        forfeit_spread=-40,
    )
    tournament = service.complete_tournament(context=HUMAN)

    bundle = build_tou_export(tournament, event_date=EVENT_DATE)
    file = bundle.files[0]
    assert file.file_name == "OPEN.TOU"
    assert file.division_label == "OPEN"
    lines = file.content.splitlines()
    assert lines[0] == "*M31.12.2026 Club Night"
    assert lines[1] == "*OPEN"
    assert lines[2] == " " * 39 + "0"
    assert lines[-1] == "*** END OF FILE ***"
    assert _row(file.content, "Alice") == ["Alice", "1501", "+2", "2450"]
    assert _row(file.content, "Bob") == ["Bob", "1502", "1", "400"]
    # Winning bye is 2000 + the recorded bye spread, not a fixed 2001.
    assert _row(file.content, "Cara") == ["Cara", "1503", "3", "2040"]
    assert _row(file.content, "Dan") == ["Dan", "1504", "4", "0000"]


def test_tou_pads_withdrawn_player_missing_rounds_and_keeps_prior_results() -> None:
    service, division_id, player_ids = _setup_service(planned_rounds=2)
    service.start_tournament(context=HUMAN)
    _pair_two_boards(service, division_id, player_ids)
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 450, 400, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 410, 390, context=HUMAN)
    service.create_round(division_id, round_number=2, context=HUMAN)
    service.withdraw_player(player_ids[3], context=HUMAN)
    service.pair_round(
        division_id,
        2,
        StrategyRef("manual", "1"),
        ManualOptions(
            boards=(ManualBoard((player_ids[0], player_ids[1]), player_ids[0]),),
            byes=(player_ids[2],),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)
    service.record_game_result(division_id, 2, 1, 430, 420, context=HUMAN)
    tournament = service.complete_tournament(context=HUMAN)

    file = build_tou_export(tournament, event_date=EVENT_DATE).files[0]
    # Round 1 result is preserved; round 2 missing result becomes self-pair 0000.
    assert _row(file.content, "Dan") == ["Dan", "1504", "+3", "390", "4", "0000"]
    assert _row(file.content, "Cara") == ["Cara", "1503", "4", "2410", "3", "2100"]
    for name in ("Alice", "Bob", "Cara", "Dan"):
        assert len(_row(file.content, name)) == 1 + 1 + 2 * 2


def test_makeup_game_fills_original_round_even_after_later_round_entry() -> None:
    service, division_id, player_ids = _setup_service(planned_rounds=2)
    service.start_tournament(context=HUMAN)
    _pair_two_boards(service, division_id, player_ids, first=(player_ids[1], player_ids[2]))
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 450, 400, context=HUMAN)
    service.record_no_show(division_id, 1, 2, player_ids[3], context=HUMAN)
    service.create_round(division_id, round_number=2, context=HUMAN)
    service.pair_round(
        division_id,
        2,
        StrategyRef("manual", "1"),
        ManualOptions(
            boards=(
                ManualBoard((player_ids[0], player_ids[2]), player_ids[0]),
                ManualBoard((player_ids[1], player_ids[3]), player_ids[1]),
            )
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)
    service.record_game_result(division_id, 2, 1, 410, 330, context=HUMAN)
    service.record_game_result(division_id, 2, 2, 380, 370, context=HUMAN)
    # The make-up is entered after both round-2 results, but belongs to round 1.
    service.record_make_up_game(division_id, 1, 2, 420, 410, context=HUMAN)
    tournament = service.complete_tournament(context=HUMAN)

    content = build_tou_export(tournament, event_date=EVENT_DATE).files[0].content
    # Board 2 round 1: Cara first, 420-410 win; Dan loses with 410.
    assert _row(content, "Cara")[:4] == ["Cara", "1503", "+4", "2420"]
    assert _row(content, "Dan")[:4] == ["Dan", "1504", "3", "410"]
    assert "2100" not in content


def test_tou_preflight_requires_verified_or_confirmed_players_and_complete_rounds() -> None:
    service, division_id, player_ids = _setup_service()
    service.start_tournament(context=HUMAN)
    _pair_two_boards(service, division_id, player_ids)
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 450, 400, context=HUMAN)
    service.record_no_show(division_id, 1, 2, player_ids[3], context=HUMAN)
    completed = service.complete_tournament(context=HUMAN)
    # Simulate a legacy in-progress/completed file that predates the start gate.
    tournament = replace(
        completed,
        divisions=tuple(
            replace(
                division,
                players=tuple(
                    replace(
                        player,
                        details=replace(
                            player.details,
                            wespa_validation=WespaValidation(),
                        ),
                    )
                    for player in division.players
                ),
            )
            for division in completed.divisions
        ),
    )
    with pytest.raises(TouExportError) as error:
        build_tou_export(tournament, event_date=EVENT_DATE)
    assert any("unverified" in issue for issue in error.value.issues)
    assert len(error.value.issues) == 4

    verified_service, verified_division, verified_ids = _setup_service()
    verified_service.start_tournament(context=HUMAN)
    _pair_two_boards(verified_service, verified_division, verified_ids)
    verified_service.start_round(verified_division, 1, context=HUMAN)
    # Active unresolved board: no 0000 padding is permitted.
    unresolved = verified_service.get_tournament()
    with pytest.raises(TouExportError) as error:
        build_tou_export(unresolved, event_date=EVENT_DATE)
    assert any("not completed" in issue for issue in error.value.issues)


def test_confirmed_new_unrated_player_exports_with_zero_rating() -> None:
    service, division_id, player_ids = _setup_service(
        player_names=("Alice", "Bob"), planned_rounds=1, verified=False
    )
    service.mark_player_new_unrated(player_ids[0], context=HUMAN)
    service.mark_player_new_unrated(player_ids[1], context=HUMAN)
    service.start_tournament(context=HUMAN)
    tournament = service.create_round(division_id, context=HUMAN)
    tournament = service.pair_round(
        division_id,
        1,
        StrategyRef("manual", "1"),
        ManualOptions(boards=(ManualBoard((player_ids[0], player_ids[1]), player_ids[0]),)),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    tournament = service.complete_tournament(context=HUMAN)
    content = build_tou_export(tournament, event_date=EVENT_DATE).files[0].content
    assert _row(content, "Alice") == ["Alice", "0000", "+2", "2400"]
    assert _row(content, "Bob") == ["Bob", "0000", "1", "350"]


def test_duplicate_division_labels_are_rejected_before_export() -> None:
    service = TournamentService(InMemoryTournamentRepository())
    service.create_tournament(
        name="Labels",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    service.add_division("Open A", context=HUMAN)
    service.add_division("Open-A", context=HUMAN)
    with pytest.raises(TouExportError) as error:
        build_tou_export(service.get_tournament(), event_date=EVENT_DATE)
    assert any("labels collide" in issue for issue in error.value.issues)
