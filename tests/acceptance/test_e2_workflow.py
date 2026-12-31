import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    CompletedGameLockedError,
    Division,
    DivisionId,
    GameOutcome,
    InvalidTransitionError,
    Player,
    PlayerId,
    PlayerStatus,
    Round,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotCompletableError,
    TournamentNotInProgressError,
    TournamentNotInSetupError,
    TournamentStatus,
)
from dornkirk.rules import DivisionStandings, StandingsRow, calculate_standings
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 2, 14, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)
WESPA_0_1 = RulesetRef("wespa", "0.1")


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


def _service(repository: SqliteTournamentRepository) -> TournamentService:
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _division_named(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"Division {name!r} was not found in test tournament.")


def _player_named(tournament: Tournament, name: str) -> Player:
    for division in tournament.divisions:
        for player in division.players:
            if player.details.name == name:
                return player
    raise AssertionError(f"Player {name!r} was not found in test tournament.")


def _board(round_: Round, number: int) -> Board:
    for board in round_.boards:
        if board.number == number:
            return board
    raise AssertionError(f"Board {number} was not found in round {round_.number}.")


def _standing_row(standings: DivisionStandings, player_id: PlayerId) -> StandingsRow:
    return next(row for row in standings.rows if row.player_id == player_id)


def _assert_unchanged(
    service: TournamentService,
    tournament: Tournament,
    history: tuple[AuditEntry, ...],
) -> None:
    assert service.get_tournament() == tournament
    assert service.audit_history() == history


def _mutate(
    service: TournamentService,
    operation: str,
    action: Callable[[], Tournament],
) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    before = service.get_tournament()
    previous_history = service.audit_history()
    after = action()
    assert after.state_version == before.state_version + 1
    history = service.audit_history()
    assert len(history) == len(previous_history) + 1
    assert history[:-1] == previous_history
    assert history[-1].version == after.state_version
    assert history[-1].operation == operation
    assert history[-1].timestamp == NOW
    assert history[-1].actor == HUMAN.actor
    assert history[-1].source is ChangeSource.HUMAN
    return after, history


def test_e2_headless_tournament_workflow_survives_copy_and_reopen(tmp_path: Path) -> None:
    source_path = tmp_path / "spring-e2.db"

    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = _service(repository)

        # Setup: defaults, setup-only configuration, two independent divisions.
        tournament = service.create_tournament(
            name="Dornkirk Spring E2 Open",
            ruleset=WESPA_0_1,
            planned_rounds=2,
            context=HUMAN,
        )
        assert tournament.ruleset == RulesetRef("wespa", "0.1")
        assert tournament.default_bye_spread == 100
        assert tournament.default_forfeit_spread == -100
        tournament, _ = _mutate(
            service,
            "tournament.reconfigure",
            lambda: service.reconfigure_tournament(
                default_bye_spread=75,
                default_forfeit_spread=-50,
                context=HUMAN,
            ),
        )
        assert tournament.default_bye_spread == 75
        assert tournament.default_forfeit_spread == -50

        tournament = service.add_division("Open", context=HUMAN)
        tournament = service.add_division("Intermediate", context=HUMAN)
        open_id = _division_named(tournament, "Open").id
        intermediate_id = _division_named(tournament, "Intermediate").id
        for name in ("Alice", "Bob", "Cara", "Dan", "Eve"):
            tournament = service.add_player(
                open_id, confirmed_player(f"{name} Example"), context=HUMAN
            )
        for name in ("Frank", "Gina", "Hana", "Ivan", "Jo", "Kai"):
            tournament = service.add_player(
                intermediate_id,
                confirmed_player(f"{name} Example"),
                context=HUMAN,
            )
        started = service.start_tournament(context=HUMAN)
        assert started.status is TournamentStatus.IN_PROGRESS

        open_before_lock = started
        open_history_before_lock = service.audit_history()
        with pytest.raises(TournamentNotInSetupError):
            service.reconfigure_tournament(default_bye_spread=20, context=HUMAN)
        _assert_unchanged(service, open_before_lock, open_history_before_lock)

        alice = _player_named(started, "Alice Example").id
        bob = _player_named(started, "Bob Example").id
        cara = _player_named(started, "Cara Example").id
        dan = _player_named(started, "Dan Example").id
        eve = _player_named(started, "Eve Example").id
        frank = _player_named(started, "Frank Example").id
        gina = _player_named(started, "Gina Example").id
        hana = _player_named(started, "Hana Example").id
        ivan = _player_named(started, "Ivan Example").id
        jo = _player_named(started, "Jo Example").id
        kai = _player_named(started, "Kai Example").id

        # Completion guard with missing rounds leaves state and audit untouched.
        with pytest.raises(TournamentNotCompletableError) as missing_rounds:
            service.complete_tournament(context=HUMAN)
        assert missing_rounds.value.reasons == (
            "division 'Open' is missing rounds 1, 2 of 2 planned rounds",
            "division 'Intermediate' is missing rounds 1, 2 of 2 planned rounds",
        )
        _assert_unchanged(service, started, open_history_before_lock)

        # Open round 1: manual boards entered out of order, orientation, default bye.
        service.create_round(open_id, context=HUMAN)
        service.set_draft_round(
            open_id,
            1,
            (
                Board(2, (cara, dan), first_player_id=dan),
                Board(1, (alice, bob), first_player_id=alice),
            ),
            context=HUMAN,
        )
        service.add_draft_standalone_outcome(
            open_id,
            1,
            eve,
            StandaloneOutcomeKind.BYE,
            context=HUMAN,
        )
        open_round_one_draft = service.get_round(open_id, 1)
        assert open_round_one_draft.status is RoundStatus.DRAFT
        assert [board.number for board in open_round_one_draft.boards] == [1, 2]
        assert _board(open_round_one_draft, 1).first_player_id == alice
        assert _board(open_round_one_draft, 2).first_player_id == dan
        assert open_round_one_draft.standalone_outcomes == (
            StandaloneOutcome(eve, StandaloneOutcomeKind.BYE, 75),
        )

        service.start_round(open_id, 1, context=HUMAN)
        open_round_one_started = service.get_round(open_id, 1)
        assert open_round_one_started.status is RoundStatus.IN_PROGRESS
        assert open_round_one_started.participants is not None
        assert set(open_round_one_started.participants) == {alice, bob, cara, dan, eve}

        # Negative scores, overridden no-show spreads, and implicit round completion.
        service.record_game_result(open_id, 1, 1, -30, -80, context=HUMAN)
        assert service.get_round(open_id, 1).status is RoundStatus.IN_PROGRESS
        service.record_no_show(
            open_id,
            1,
            2,
            dan,
            bye_spread=-25,
            forfeit_spread=15,
            context=HUMAN,
        )
        assert service.get_round(open_id, 1).status is RoundStatus.COMPLETED
        assert _board(service.get_round(open_id, 1), 2).outcome == ByeForfeitOutcome(
            bye_player_id=cara,
            bye_spread=-25,
            forfeit_spread=15,
        )

        standings_before_correction = service.get_division_standings(open_id)
        assert [row.player_name for row in standings_before_correction.rows] == [
            "Eve Example",
            "Alice Example",
            "Cara Example",
            "Dan Example",
            "Bob Example",
        ]
        assert _standing_row(standings_before_correction, alice).points == Decimal("1")
        assert _standing_row(standings_before_correction, alice).spread == 50
        assert _standing_row(standings_before_correction, cara).spread == -25

        # Correct a completed round while the tournament is still in progress.
        corrected_round, _ = _mutate(
            service,
            "result.game.correct",
            lambda: service.correct_game_result(open_id, 1, 1, -40, -10, context=HUMAN),
        )
        assert service.get_round(open_id, 1).status is RoundStatus.COMPLETED
        assert _board(service.get_round(open_id, 1), 1).outcome == GameOutcome(-40, -10)
        standings_after_correction = service.get_division_standings(open_id)
        assert [row.player_name for row in standings_after_correction.rows] == [
            "Eve Example",
            "Bob Example",
            "Cara Example",
            "Dan Example",
            "Alice Example",
        ]
        assert _standing_row(standings_after_correction, bob).points == Decimal("1")
        assert _standing_row(standings_after_correction, bob).spread == 30
        assert _standing_row(standings_after_correction, alice).points == Decimal("0")
        assert _standing_row(standings_after_correction, alice).spread == -30
        assert corrected_round.state_version == service.get_tournament().state_version

        # Completed-game lock: altering or removing a recorded game fails atomically.
        completed_board_one = _board(service.get_round(open_id, 1), 1)
        non_game_board_two = _board(service.get_round(open_id, 1), 2)
        locked_snapshot = service.get_tournament()
        locked_history = service.audit_history()
        lock_attempts: tuple[Callable[[], Tournament], ...] = (
            lambda: service.repair_round(open_id, 1, (non_game_board_two,), context=HUMAN),
            lambda: service.repair_round(
                open_id,
                1,
                (
                    Board(
                        1,
                        (alice, bob),
                        first_player_id=bob,
                        outcome=completed_board_one.outcome,
                    ),
                    non_game_board_two,
                ),
                context=HUMAN,
            ),
        )
        for attempt in lock_attempts:
            with pytest.raises(CompletedGameLockedError) as locked_error:
                attempt()
            assert locked_error.value.board_number == 1
            _assert_unchanged(service, locked_snapshot, locked_history)

        # Independent division numbering: Intermediate rounds 1 and 2 exist while
        # Open has only round 1.
        service.create_round(intermediate_id, context=HUMAN)
        service.create_round(intermediate_id, context=HUMAN)
        tournament = service.get_tournament()
        assert [round_.number for round_ in _division_named(tournament, "Open").rounds] == [1]
        assert [round_.number for round_ in _division_named(tournament, "Intermediate").rounds] == [
            1,
            2,
        ]

        # Withdraw Kai before Intermediate round 1 is drafted.
        tournament, _ = _mutate(
            service,
            "player.withdraw",
            lambda: service.withdraw_player(kai, context=HUMAN),
        )
        assert _player_named(tournament, "Kai Example").status is PlayerStatus.WITHDRAWN
        assert service.get_round(intermediate_id, 1).status is RoundStatus.DRAFT
        assert service.get_round(intermediate_id, 2).status is RoundStatus.DRAFT

        # Intermediate round 1: default no-show spreads, draw, standalone forfeit.
        service.set_draft_round(
            intermediate_id,
            1,
            (
                Board(2, (hana, ivan), first_player_id=hana),
                Board(1, (frank, gina), first_player_id=gina),
            ),
            context=HUMAN,
        )
        service.add_draft_standalone_outcome(
            intermediate_id,
            1,
            jo,
            StandaloneOutcomeKind.FORFEIT,
            context=HUMAN,
        )
        intermediate_round_one_draft = service.get_round(intermediate_id, 1)
        assert [board.number for board in intermediate_round_one_draft.boards] == [1, 2]
        assert intermediate_round_one_draft.standalone_outcomes == (
            StandaloneOutcome(jo, StandaloneOutcomeKind.FORFEIT, -50),
        )
        service.start_round(intermediate_id, 1, context=HUMAN)
        assert service.get_round(intermediate_id, 1).status is RoundStatus.IN_PROGRESS
        service.record_no_show(intermediate_id, 1, 1, gina, context=HUMAN)
        service.record_game_result(intermediate_id, 1, 2, 300, 300, context=HUMAN)
        assert service.get_round(intermediate_id, 1).status is RoundStatus.COMPLETED
        assert _board(service.get_round(intermediate_id, 1), 1).outcome == ByeForfeitOutcome(
            bye_player_id=frank,
            bye_spread=75,
            forfeit_spread=-50,
        )

        # All division players are in standings, including withdrawn and no-outcome players;
        # ties share standard competition ranks and display numbers order tied rows.
        intermediate_standings = service.get_division_standings(intermediate_id)
        assert [row.player_name for row in intermediate_standings.rows] == [
            "Frank Example",
            "Hana Example",
            "Ivan Example",
            "Kai Example",
            "Gina Example",
            "Jo Example",
        ]
        assert [row.rank for row in intermediate_standings.rows] == [1, 2, 2, 4, 5, 5]
        kai_row = _standing_row(intermediate_standings, kai)
        assert kai_row.player_status is PlayerStatus.WITHDRAWN
        assert kai_row.points == Decimal("0")
        assert kai_row.games_played == 0
        assert _standing_row(intermediate_standings, gina).forfeits == 1
        assert _standing_row(intermediate_standings, gina).games_played == 0
        assert _standing_row(intermediate_standings, jo).forfeits == 1
        assert _standing_row(intermediate_standings, jo).games_played == 0

        # Open round 2 is entered before Open round 1's make-up result.
        service.create_round(open_id, context=HUMAN)
        service.set_draft_round(
            open_id,
            2,
            (
                Board(2, (bob, cara), first_player_id=bob),
                Board(1, (alice, eve), first_player_id=alice),
            ),
            context=HUMAN,
        )
        service.add_draft_standalone_outcome(
            open_id,
            2,
            dan,
            StandaloneOutcomeKind.BYE,
            context=HUMAN,
        )
        service.start_round(open_id, 2, context=HUMAN)
        service.record_game_result(open_id, 2, 2, 400, 350, context=HUMAN)
        assert [
            round_.number for round_ in _division_named(service.get_tournament(), "Open").rounds
        ] == [1, 2]
        open_round_two_before_make_up = service.get_round(open_id, 2)
        standings_before_make_up = service.get_division_standings(open_id)
        assert _standing_row(standings_before_make_up, dan).points == Decimal("1")
        assert _standing_row(standings_before_make_up, dan).spread == 90
        assert _standing_row(standings_before_make_up, cara).spread == -75

        made_up, _ = _mutate(
            service,
            "result.make_up.record",
            lambda: service.record_make_up_game(open_id, 1, 2, 360, 320, context=HUMAN),
        )
        made_up_board = _board(service.get_round(open_id, 1), 2)
        assert made_up_board.number == 2
        assert made_up_board.players == (cara, dan)
        assert made_up_board.first_player_id == dan
        assert made_up_board.outcome == GameOutcome(360, 320)
        assert service.get_round(open_id, 1).status is RoundStatus.COMPLETED
        assert service.get_round(open_id, 2) == open_round_two_before_make_up
        assert made_up.state_version == service.get_tournament().state_version
        standings_after_make_up = service.get_division_standings(open_id)
        assert _standing_row(standings_after_make_up, cara).points == Decimal("1")
        assert _standing_row(standings_after_make_up, cara).spread == -10
        assert _standing_row(standings_after_make_up, dan).spread == 35
        assert _standing_row(standings_after_make_up, eve).spread == 75
        assert [row.player_name for row in standings_after_make_up.rows] == [
            "Bob Example",
            "Eve Example",
            "Dan Example",
            "Cara Example",
            "Alice Example",
        ]

        # Withdraw Alice from Open round 2 with the default opponent bye.
        withdrawn, _ = _mutate(
            service,
            "player.withdraw",
            lambda: service.withdraw_player(alice, context=HUMAN),
        )
        assert _player_named(withdrawn, "Alice Example").status is PlayerStatus.WITHDRAWN
        open_round_one_after_withdrawal = service.get_round(open_id, 1)
        assert _board(open_round_one_after_withdrawal, 1).outcome == GameOutcome(-40, -10)
        open_round_two_after_withdrawal = service.get_round(open_id, 2)
        assert open_round_two_after_withdrawal.status is RoundStatus.COMPLETED
        assert [board.number for board in open_round_two_after_withdrawal.boards] == [2]
        assert open_round_two_after_withdrawal.participants is not None
        assert set(open_round_two_after_withdrawal.participants) == {bob, cara, dan, eve}
        assert set(open_round_two_after_withdrawal.standalone_outcomes) == {
            StandaloneOutcome(dan, StandaloneOutcomeKind.BYE, 75),
            StandaloneOutcome(eve, StandaloneOutcomeKind.BYE, 75),
        }
        standings_after_withdrawal = service.get_division_standings(open_id)
        assert _standing_row(standings_after_withdrawal, eve).points == Decimal("2")
        assert _standing_row(standings_after_withdrawal, eve).spread == 150
        assert _standing_row(standings_after_withdrawal, eve).byes == 2
        assert _standing_row(standings_after_withdrawal, alice).points == Decimal("0")
        assert _standing_row(standings_after_withdrawal, alice).player_status is (
            PlayerStatus.WITHDRAWN
        )

        # Re-entry is status-only; repair explicitly restores Alice into the older round.
        reinstated, _ = _mutate(
            service,
            "player.reinstate",
            lambda: service.reinstate_player(alice, context=HUMAN),
        )
        assert _player_named(reinstated, "Alice Example").status is PlayerStatus.ACTIVE
        assert service.get_round(open_id, 1) == open_round_one_after_withdrawal
        assert service.get_round(open_id, 2) == open_round_two_after_withdrawal

        completed_game_board_two = _board(open_round_two_after_withdrawal, 2)
        repaired_open, _ = _mutate(
            service,
            "round.repair",
            lambda: service.repair_round(
                open_id,
                2,
                (
                    Board(1, (alice, eve), first_player_id=alice),
                    completed_game_board_two,
                ),
                (StandaloneOutcome(dan, StandaloneOutcomeKind.BYE, 75),),
                context=HUMAN,
            ),
        )
        repaired_open_round = service.get_round(open_id, 2)
        assert repaired_open.state_version == service.get_tournament().state_version
        assert repaired_open_round.status is RoundStatus.IN_PROGRESS
        assert repaired_open_round.participants is not None
        assert set(repaired_open_round.participants) == {alice, bob, cara, dan, eve}
        assert _board(repaired_open_round, 1) == Board(1, (alice, eve), first_player_id=alice)
        assert _board(repaired_open_round, 2) == completed_game_board_two
        assert repaired_open_round.standalone_outcomes == (
            StandaloneOutcome(dan, StandaloneOutcomeKind.BYE, 75),
        )

        # Ordinary game entry resolves the repaired pairing; the withdrawn board is not a
        # make-up replacement because repair recreated it as an unresolved board.
        service.record_game_result(open_id, 2, 1, 380, 320, context=HUMAN)
        assert service.get_round(open_id, 2).status is RoundStatus.COMPLETED
        standings_after_reentry = service.get_division_standings(open_id)
        assert _standing_row(standings_after_reentry, alice).points == Decimal("1")
        assert _standing_row(standings_after_reentry, alice).spread == 30
        assert _standing_row(standings_after_reentry, eve).points == Decimal("1")
        assert _standing_row(standings_after_reentry, eve).spread == 15
        assert _standing_row(standings_after_reentry, eve).byes == 1
        assert [row.player_name for row in standings_after_reentry.rows] == [
            "Bob Example",
            "Dan Example",
            "Alice Example",
            "Eve Example",
            "Cara Example",
        ]

        # Disqualification conversion preserves board identity and orientation.
        open_round_one_before_conversion = service.get_round(open_id, 1)
        converted, _ = _mutate(
            service,
            "result.game.convert_to_bye_forfeit",
            lambda: service.convert_game_to_bye_forfeit(open_id, 2, 2, cara, context=HUMAN),
        )
        converted_board = _board(service.get_round(open_id, 2), 2)
        assert converted_board.number == 2
        assert converted_board.players == (bob, cara)
        assert converted_board.first_player_id == bob
        assert converted_board.outcome == ByeForfeitOutcome(bob, 75, -50)
        assert service.get_round(open_id, 2).status is RoundStatus.COMPLETED
        assert service.get_round(open_id, 1) == open_round_one_before_conversion
        assert converted.state_version == service.get_tournament().state_version
        standings_after_conversion = service.get_division_standings(open_id)
        bob_row = _standing_row(standings_after_conversion, bob)
        assert bob_row.points == Decimal("2")
        assert bob_row.spread == 105
        assert bob_row.wins == 1
        assert bob_row.byes == 1
        assert bob_row.games_played == 1
        cara_row = _standing_row(standings_after_conversion, cara)
        assert cara_row.points == Decimal("1")
        assert cara_row.spread == -10
        assert cara_row.wins == 1
        assert cara_row.forfeits == 1
        assert cara_row.losses == 0
        assert cara_row.games_played == 1
        assert _standing_row(standings_after_conversion, bob).points == Decimal("2")

        # Intermediate round 2: withdrawal with opponents_get_bye=False leaves Ivan unpaired.
        service.set_draft_round(
            intermediate_id,
            2,
            (
                Board(1, (frank, hana), first_player_id=frank),
                Board(2, (gina, ivan), first_player_id=ivan),
            ),
            context=HUMAN,
        )
        service.add_draft_standalone_outcome(
            intermediate_id,
            2,
            jo,
            StandaloneOutcomeKind.BYE,
            context=HUMAN,
        )
        service.start_round(intermediate_id, 2, context=HUMAN)
        service.record_game_result(intermediate_id, 2, 1, 420, 390, context=HUMAN)
        _, _ = _mutate(
            service,
            "player.withdraw",
            lambda: service.withdraw_player(
                gina,
                opponents_get_bye=False,
                context=HUMAN,
            ),
        )
        intermediate_round_two_after_withdrawal = service.get_round(intermediate_id, 2)
        assert intermediate_round_two_after_withdrawal.status is RoundStatus.IN_PROGRESS
        assert [board.number for board in intermediate_round_two_after_withdrawal.boards] == [1]
        assert intermediate_round_two_after_withdrawal.participants is not None
        assert set(intermediate_round_two_after_withdrawal.participants) == {
            frank,
            hana,
            ivan,
            jo,
        }
        assert intermediate_round_two_after_withdrawal.standalone_outcomes == (
            StandaloneOutcome(jo, StandaloneOutcomeKind.BYE, 75),
        )

        # Reinstate Kai, then repair the older completed round 1 to include Kai.
        service.reinstate_player(kai, context=HUMAN)
        assert service.get_round(intermediate_id, 1).status is RoundStatus.COMPLETED
        assert service.get_round(intermediate_id, 2) == intermediate_round_two_after_withdrawal
        intermediate_round_one = service.get_round(intermediate_id, 1)
        intermediate_completed_game = _board(intermediate_round_one, 2)
        intermediate_bye_forfeit = _board(intermediate_round_one, 1)
        repaired_intermediate_one, _ = _mutate(
            service,
            "round.repair",
            lambda: service.repair_round(
                intermediate_id,
                1,
                (
                    intermediate_bye_forfeit,
                    intermediate_completed_game,
                    Board(3, (kai, jo), first_player_id=kai),
                ),
                context=HUMAN,
            ),
        )
        intermediate_round_one_repaired = service.get_round(intermediate_id, 1)
        assert intermediate_round_one_repaired.status is RoundStatus.IN_PROGRESS
        assert intermediate_round_one_repaired.participants is not None
        assert kai in intermediate_round_one_repaired.participants
        assert _board(intermediate_round_one_repaired, 2) == intermediate_completed_game
        assert _board(intermediate_round_one_repaired, 3) == Board(
            3,
            (kai, jo),
            first_player_id=kai,
        )
        assert intermediate_round_one_repaired.standalone_outcomes == ()
        assert service.get_round(intermediate_id, 2) == intermediate_round_two_after_withdrawal
        assert repaired_intermediate_one.state_version == service.get_tournament().state_version

        service.record_game_result(intermediate_id, 1, 3, 350, 280, context=HUMAN)
        assert service.get_round(intermediate_id, 1).status is RoundStatus.COMPLETED
        assert service.get_round(intermediate_id, 2) == intermediate_round_two_after_withdrawal
        standings_after_repair = service.get_division_standings(intermediate_id)
        assert _standing_row(standings_after_repair, kai).points == Decimal("1")
        assert _standing_row(standings_after_repair, kai).spread == 70
        assert _standing_row(standings_after_repair, jo).points == Decimal("1")
        assert _standing_row(standings_after_repair, jo).spread == 5

        # Completion guard refuses while Intermediate round 2 is still in progress.
        guard_snapshot = service.get_tournament()
        guard_history = service.audit_history()
        with pytest.raises(TournamentNotCompletableError) as incomplete:
            service.complete_tournament(context=HUMAN)
        assert incomplete.value.reasons == ("division 'Intermediate' round 2 is in_progress",)
        _assert_unchanged(service, guard_snapshot, guard_history)

        # Manual repair resolves Ivan's unpaired entry with a standalone bye.
        intermediate_round_two = service.get_round(intermediate_id, 2)
        intermediate_round_two_completed_game = _board(intermediate_round_two, 1)
        _, _ = _mutate(
            service,
            "round.repair",
            lambda: service.repair_round(
                intermediate_id,
                2,
                (intermediate_round_two_completed_game,),
                (
                    StandaloneOutcome(ivan, StandaloneOutcomeKind.BYE, 75),
                    StandaloneOutcome(jo, StandaloneOutcomeKind.BYE, 75),
                ),
                context=HUMAN,
            ),
        )
        assert service.get_round(intermediate_id, 2).status is RoundStatus.COMPLETED
        assert service.get_round(intermediate_id, 2).boards == (
            intermediate_round_two_completed_game,
        )
        intermediate_final_standings = service.get_division_standings(intermediate_id)
        assert [row.player_name for row in intermediate_final_standings.rows] == [
            "Frank Example",
            "Ivan Example",
            "Kai Example",
            "Jo Example",
            "Hana Example",
            "Gina Example",
        ]
        assert _standing_row(intermediate_final_standings, ivan).points == Decimal("1.5")
        assert _standing_row(intermediate_final_standings, ivan).spread == 75
        assert _standing_row(intermediate_final_standings, gina).player_status is (
            PlayerStatus.WITHDRAWN
        )
        assert _standing_row(intermediate_final_standings, gina).forfeits == 1
        assert _standing_row(intermediate_final_standings, kai).games_played == 1

        # Complete the tournament, then refuse mutations while completed.
        completed, _ = _mutate(
            service,
            "tournament.complete",
            lambda: service.complete_tournament(context=HUMAN),
        )
        assert completed.status is TournamentStatus.COMPLETED
        completed_snapshot = service.get_tournament()
        completed_history = service.audit_history()
        completed_rounds = tuple(division.rounds for division in completed_snapshot.divisions)
        completed_mutations: tuple[Callable[[], Tournament], ...] = (
            lambda: service.create_round(open_id, context=HUMAN),
            lambda: service.correct_game_result(open_id, 1, 1, -50, 0, context=HUMAN),
            lambda: service.repair_round(open_id, 2, (), context=HUMAN),
            lambda: service.withdraw_player(alice, context=HUMAN),
            lambda: service.convert_game_to_bye_forfeit(open_id, 2, 1, alice, context=HUMAN),
            lambda: service.record_make_up_game(open_id, 1, 1, 400, 300, context=HUMAN),
        )
        for attempt in completed_mutations:
            with pytest.raises(TournamentNotInProgressError):
                attempt()
        with pytest.raises(TournamentNotInSetupError):
            service.reconfigure_tournament(name="Locked", context=HUMAN)
        _assert_unchanged(service, completed_snapshot, completed_history)
        with pytest.raises(InvalidTransitionError):
            service.complete_tournament(context=HUMAN)
        _assert_unchanged(service, completed_snapshot, completed_history)

        # Reopen explicitly, correct a game in a completed round, and re-complete.
        reopened, _ = _mutate(
            service,
            "tournament.reopen",
            lambda: service.reopen_tournament(context=HUMAN),
        )
        assert reopened.status is TournamentStatus.IN_PROGRESS
        assert tuple(division.rounds for division in reopened.divisions) == completed_rounds
        assert reopened.divisions == completed_snapshot.divisions

        standings_before_reopen_correction = service.get_division_standings(open_id)
        assert _standing_row(standings_before_reopen_correction, alice).points == Decimal("1")
        assert _standing_row(standings_before_reopen_correction, bob).spread == 105

        reopened_corrected, _ = _mutate(
            service,
            "result.game.correct",
            lambda: service.correct_game_result(open_id, 1, 1, -10, -40, context=HUMAN),
        )
        assert reopened_corrected.status is TournamentStatus.IN_PROGRESS
        assert service.get_round(open_id, 1).status is RoundStatus.COMPLETED
        standings_after_reopen_correction = service.get_division_standings(open_id)
        assert _standing_row(standings_after_reopen_correction, alice).points == Decimal("2")
        assert _standing_row(standings_after_reopen_correction, alice).spread == 90
        assert _standing_row(standings_after_reopen_correction, bob).points == Decimal("1")
        assert _standing_row(standings_after_reopen_correction, bob).spread == 45

        final_tournament, final_history = _mutate(
            service,
            "tournament.complete",
            lambda: service.complete_tournament(context=HUMAN),
        )
        assert final_tournament.status is TournamentStatus.COMPLETED
        final_open_standings = service.get_division_standings(open_id)
        final_intermediate_standings = service.get_division_standings(intermediate_id)
        assert final_open_standings == calculate_standings(final_tournament, open_id)
        assert final_intermediate_standings == calculate_standings(
            final_tournament,
            intermediate_id,
        )

        assert [row.player_name for row in final_open_standings.rows] == [
            "Alice Example",
            "Bob Example",
            "Dan Example",
            "Eve Example",
            "Cara Example",
        ]
        alice_final = _standing_row(final_open_standings, alice)
        assert alice_final.rank == 1
        assert alice_final.points == Decimal("2")
        assert alice_final.spread == 90
        assert alice_final.wins == 2
        assert alice_final.games_played == 2
        bob_final = _standing_row(final_open_standings, bob)
        assert bob_final.points == Decimal("1")
        assert bob_final.spread == 45
        assert bob_final.byes == 1
        assert bob_final.losses == 1
        assert bob_final.games_played == 1
        assert _standing_row(final_open_standings, dan).spread == 35
        assert _standing_row(final_open_standings, eve).spread == 15
        assert _standing_row(final_open_standings, cara).spread == -10

        assert [row.rank for row in final_intermediate_standings.rows] == [1, 2, 3, 4, 5, 6]
        assert _standing_row(final_intermediate_standings, frank).points == Decimal("2")
        assert _standing_row(final_intermediate_standings, frank).spread == 105
        assert _standing_row(final_intermediate_standings, ivan).points == Decimal("1.5")
        assert _standing_row(final_intermediate_standings, ivan).spread == 75

        assert isinstance(final_history, tuple)
        assert len(final_history) == final_tournament.state_version
        assert [entry.version for entry in final_history] == list(
            range(1, final_tournament.state_version + 1)
        )
        assert all(entry.actor == HUMAN.actor for entry in final_history)
        assert [entry.operation for entry in final_history[-3:]] == [
            "tournament.reopen",
            "result.game.correct",
            "tournament.complete",
        ]
        operations = {entry.operation for entry in final_history}
        assert {
            "tournament.reopen",
            "tournament.complete",
            "player.withdraw",
            "player.reinstate",
            "round.repair",
            "result.game.record",
            "result.game.correct",
            "result.no_show.record",
            "result.make_up.record",
            "result.game.convert_to_bye_forfeit",
        } <= operations

    # Cleanly closed database is one file; copy and reopen the copy.
    copy_path = tmp_path / "copied-spring-e2.db"
    shutil.copyfile(source_path, copy_path)
    assert copy_path.read_bytes() == source_path.read_bytes()
    assert sorted(item.name for item in tmp_path.iterdir()) == [
        copy_path.name,
        source_path.name,
    ]

    with SqliteTournamentRepository.open(copy_path) as reopened_repository:
        reopened_service = _service(reopened_repository)
        reopened_tournament = reopened_service.get_tournament()
        reopened_history = reopened_service.audit_history()
        reopened_open_standings = reopened_service.get_division_standings(open_id)
        reopened_intermediate_standings = reopened_service.get_division_standings(intermediate_id)

    assert reopened_tournament == final_tournament
    assert reopened_tournament.state_version == final_tournament.state_version
    assert reopened_history == final_history
    assert reopened_open_standings == final_open_standings
    assert reopened_intermediate_standings == final_intermediate_standings
    assert reopened_open_standings.rows == final_open_standings.rows
    assert reopened_intermediate_standings.rows == final_intermediate_standings.rows
    assert [row.player_name for row in reopened_open_standings.rows] == [
        "Alice Example",
        "Bob Example",
        "Dan Example",
        "Eve Example",
        "Cara Example",
    ]
    assert [entry.version for entry in reopened_history] == list(
        range(1, reopened_tournament.state_version + 1)
    )


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_headless_tournament_example_runs_and_persists_results(tmp_path: Path) -> None:
    script = _repository_root() / "examples" / "headless_tournament.py"
    database_path = tmp_path / "tournament-example.db"

    result = subprocess.run(
        [sys.executable, str(script), str(database_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Dornkirk Friday Swiss" in result.stdout
    assert "Cara Example" in result.stdout
    assert "spread +40" in result.stdout
    assert "rank 2" in result.stdout or "2. Alice Example" in result.stdout

    with SqliteTournamentRepository.open(database_path) as repository:
        service = _service(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
        division = _division_named(tournament, "Open")
        standings = service.get_division_standings(division.id)

    assert tournament.status is TournamentStatus.COMPLETED
    assert tournament.ruleset == RulesetRef("wespa", "0.1")
    assert [round_.number for round_ in division.rounds] == [1, 2]
    assert all(round_.status is RoundStatus.COMPLETED for round_ in division.rounds)
    assert [row.player_name for row in standings.rows] == [
        "Cara Example",
        "Alice Example",
        "Bob Example",
        "Dan Example",
    ]
    assert [row.rank for row in standings.rows] == [1, 2, 2, 4]
    assert [row.points for row in standings.rows] == [
        Decimal("1.5"),
        Decimal("1"),
        Decimal("1"),
        Decimal("0.5"),
    ]
    assert [row.spread for row in standings.rows] == [40, 20, 20, -80]
    assert len(history) == tournament.state_version
    assert [entry.operation for entry in history[-3:]] == [
        "result.game.record",
        "result.game.record",
        "tournament.complete",
    ]
    assert sorted(item.name for item in tmp_path.iterdir()) == [database_path.name]


def test_headless_tournament_example_rejects_existing_file_and_bad_usage(
    tmp_path: Path,
) -> None:
    script = _repository_root() / "examples" / "headless_tournament.py"
    existing = tmp_path / "existing.db"
    existing.write_bytes(b"keep")

    usage = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert usage.returncode == 2
    assert "Usage:" in usage.stderr

    refused = subprocess.run(
        [sys.executable, str(script), str(existing)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 1
    assert "Could not create example tournament" in refused.stderr
    assert existing.read_bytes() == b"keep"
