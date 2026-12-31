"""Application provenance preservation and clearing across existing operations."""

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from dornkirk.application import (
    Actor,
    AuditEntry,
    AuditValue,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    PairingProvenance,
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
    TournamentStatus,
)
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = RulesetRef("wespa", "0.1")
TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
PLAYERS = (P1, P2, P3, P4, P5)
PROVENANCE = PairingProvenance(
    ruleset=RULESET,
    strategy_identifier="seeded_random",
    strategy_version="1",
    input_snapshot='{"options":{"kind":"seeded_random"},"round_number":1,"seed":42}',
    seed=42,
)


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


def _players() -> tuple[Player, ...]:
    return tuple(
        Player(
            id=player_id,
            display_number=number,
            details=confirmed_player(f"Player {number}"),
        )
        for number, player_id in enumerate(PLAYERS, start=1)
    )


def _seeded_tournament(round_: Round | None) -> Tournament:
    rounds = () if round_ is None else (round_,)
    return Tournament(
        id=TOURNAMENT_ID,
        name="Provenance Open",
        ruleset=RULESET,
        planned_rounds=2,
        status=TournamentStatus.IN_PROGRESS,
        state_version=1,
        divisions=(
            Division(
                id=DIV_A,
                name="Open",
                players=_players(),
                rounds=rounds,
            ),
        ),
    )


def _seeded_service(tournament: Tournament) -> TournamentService:
    repository = InMemoryTournamentRepository()
    repository.create(
        tournament,
        AuditEntry(
            version=1,
            timestamp=NOW,
            operation="test.seed",
            actor=HUMAN.actor,
            source=HUMAN.source,
        ),
    )
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _draft_round() -> Round:
    return Round(
        number=1,
        boards=(Board(1, (P1, P2), first_player_id=P1),),
        standalone_outcomes=(StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
        participants=None,
        pairing_provenance=PROVENANCE,
    )


def _complete_draft_round() -> Round:
    return Round(
        number=1,
        boards=(
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4)),
        ),
        standalone_outcomes=(StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
        participants=None,
        pairing_provenance=PROVENANCE,
    )


def _started_round() -> Round:
    return Round(
        number=1,
        boards=(
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4)),
        ),
        standalone_outcomes=(StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
        participants=PLAYERS,
        pairing_provenance=PROVENANCE,
    )


def _mutate(
    service: TournamentService,
    operation: str,
    action: Callable[[], Tournament],
) -> tuple[Tournament, dict[str, AuditValue]]:
    before = service.get_tournament()
    previous_history = service.audit_history()
    after = action()
    assert after.state_version == before.state_version + 1
    history = service.audit_history()
    assert len(history) == len(previous_history) + 1
    assert history[:-1] == previous_history
    entry = history[-1]
    assert entry.version == after.state_version
    assert entry.operation == operation
    return after, entry.details_dict()


def _round(tournament: Tournament) -> Round:
    return tournament.divisions[0].rounds[0]


def test_creating_a_new_round_has_no_provenance() -> None:
    service = _seeded_service(_seeded_tournament(None))

    tournament, _ = _mutate(
        service,
        "round.create",
        lambda: service.create_round(DIV_A, context=HUMAN),
    )

    assert _round(tournament).pairing_provenance is None


def test_start_round_preserves_provenance() -> None:
    service = _seeded_service(_seeded_tournament(_complete_draft_round()))

    tournament, _ = _mutate(
        service,
        "round.start",
        lambda: service.start_round(DIV_A, 1, context=HUMAN),
    )

    started = _round(tournament)
    assert started.pairing_provenance == PROVENANCE
    assert started.status is RoundStatus.IN_PROGRESS
    assert started.participants == tuple(sorted(PLAYERS, key=str))


def test_results_corrections_repairs_make_up_and_conversion_preserve_provenance() -> None:
    service = _seeded_service(_seeded_tournament(_started_round()))

    tournament, _ = _mutate(
        service,
        "result.game.record",
        lambda: service.record_game_result(DIV_A, 1, 1, 400, 350, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.game.correct",
        lambda: service.correct_game_result(DIV_A, 1, 1, 410, 340, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.no_show.record",
        lambda: service.record_no_show(DIV_A, 1, 2, P4, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.bye_forfeit.correct_spread",
        lambda: service.correct_bye_forfeit_spread(
            DIV_A,
            1,
            2,
            bye_spread=75,
            context=HUMAN,
        ),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.standalone.correct_spread",
        lambda: service.correct_standalone_outcome_spread(DIV_A, 1, P5, 125, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.make_up.record",
        lambda: service.record_make_up_game(DIV_A, 1, 2, 360, 350, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    tournament, _ = _mutate(
        service,
        "result.game.convert_to_bye_forfeit",
        lambda: service.convert_game_to_bye_forfeit(DIV_A, 1, 2, P4, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE

    completed_game_board = next(board for board in _round(tournament).boards if board.number == 1)
    tournament, _ = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            DIV_A,
            1,
            (completed_game_board, Board(2, (P3, P4))),
            (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 125),),
            context=HUMAN,
        ),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE


def test_withdrawal_and_reinstatement_preserve_provenance_in_started_round() -> None:
    service = _seeded_service(_seeded_tournament(_started_round()))

    tournament, _ = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(P1, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE
    player = next(player for player in tournament.divisions[0].players if player.id == P1)
    assert player.status is PlayerStatus.WITHDRAWN

    tournament, _ = _mutate(
        service,
        "player.reinstate",
        lambda: service.reinstate_player(P1, context=HUMAN),
    )
    assert _round(tournament).pairing_provenance == PROVENANCE
    player = next(player for player in tournament.divisions[0].players if player.id == P1)
    assert player.status is PlayerStatus.ACTIVE


def test_withdrawal_preserves_provenance_in_draft_round() -> None:
    service = _seeded_service(_seeded_tournament(_draft_round()))

    tournament, _ = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(P1, context=HUMAN),
    )

    assert _round(tournament).pairing_provenance == PROVENANCE
    assert all(P1 not in board.players for board in _round(tournament).boards)


def test_every_direct_draft_edit_clears_provenance() -> None:
    cases: tuple[tuple[str, Callable[[TournamentService], Tournament]], ...] = (
        (
            "round.draft.replace",
            lambda service: service.set_draft_round(
                DIV_A,
                1,
                (Board(1, (P1, P2), first_player_id=P1),),
                (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
                context=HUMAN,
            ),
        ),
        (
            "round.board.add",
            lambda service: service.add_draft_board(DIV_A, 1, 2, P3, P4, context=HUMAN),
        ),
        (
            "round.board.remove",
            lambda service: service.remove_draft_board(DIV_A, 1, 1, context=HUMAN),
        ),
        (
            "round.board.set_players",
            lambda service: service.set_draft_board_players(DIV_A, 1, 1, P1, P3, context=HUMAN),
        ),
        (
            "round.board.set_number",
            lambda service: service.set_draft_board_number(DIV_A, 1, 1, 2, context=HUMAN),
        ),
        (
            "round.board.set_first_player",
            lambda service: service.set_draft_board_first_player(
                DIV_A,
                1,
                1,
                P2,
                context=HUMAN,
            ),
        ),
        (
            "round.standalone.add",
            lambda service: service.add_draft_standalone_outcome(
                DIV_A,
                1,
                P3,
                StandaloneOutcomeKind.BYE,
                context=HUMAN,
            ),
        ),
        (
            "round.standalone.remove",
            lambda service: service.remove_draft_standalone_outcome(
                DIV_A,
                1,
                P5,
                context=HUMAN,
            ),
        ),
    )

    for operation, action in cases:
        service = _seeded_service(_seeded_tournament(_draft_round()))
        tournament, _ = _mutate(service, operation, partial(action, service))
        assert _round(tournament).pairing_provenance is None
