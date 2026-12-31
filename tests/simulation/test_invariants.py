from collections.abc import Callable
from dataclasses import replace
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    GameOutcome,
    PairingProvenance,
    Player,
    PlayerId,
    Round,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.rules import DivisionStandings, StandingsRow, calculate_standings
from dornkirk.simulation import (
    InvariantCode,
    InvariantViolation,
    SimulationRunResult,
    SimulationScenario,
    check_round_invariants,
    check_standings_invariants,
    check_tournament_invariants,
    derive_and_check_standings,
    run_simulation,
)
from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef
from tests.support import confirmed_player

P1 = PlayerId(UUID(int=101))
P2 = PlayerId(UUID(int=102))
P3 = PlayerId(UUID(int=103))
P4 = PlayerId(UUID(int=104))
UNKNOWN = PlayerId(UUID(int=999))
DEFAULT_DIVISION_ID = DivisionId(UUID(int=201))
RULESET = RulesetRef("wespa", "0.1")


def _division(
    players: tuple[PlayerId, ...] = (P1, P2, P3, P4),
    *,
    rounds: tuple[Round, ...] = (),
    division_id: DivisionId = DEFAULT_DIVISION_ID,
) -> Division:
    return Division(
        id=division_id,
        name="Open",
        players=tuple(
            Player(
                id=player_id,
                display_number=index,
                details=confirmed_player(f"Player {index}"),
            )
            for index, player_id in enumerate(players, start=1)
        ),
        rounds=rounds,
    )


def _draft_round() -> Round:
    return Round(
        number=1,
        boards=(
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4), first_player_id=P3),
        ),
    )


def _completed_round() -> Round:
    draft = _draft_round()
    boards = tuple(
        replace(board, outcome=GameOutcome(400 + board.number, 300)) for board in draft.boards
    )
    return Round(number=1, boards=boards, participants=(P1, P2, P3, P4))


def _started_round_unresolved() -> Round:
    return Round(
        number=1,
        boards=(
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4), first_player_id=P3),
        ),
        participants=(P1, P2, P3, P4),
    )


def _codes(violations: tuple[InvariantViolation, ...]) -> set[InvariantCode]:
    return {violation.code for violation in violations}


def _plan(planned_rounds: int = 2) -> TournamentPlan:
    players = tuple(
        PlanPlayer(key, PlanPlayerDetails(key.title(), rating=1800 - index * 100))
        for index, key in enumerate(("a", "b", "c", "d"))
    )
    return TournamentPlan(
        name="Invariant Open",
        planned_rounds=planned_rounds,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", ("a", "b", "c", "d")),)
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector.every_round(),
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        ),
    )


def _completed_run(
    planned_rounds: int = 2,
) -> tuple[TournamentPlan, SimulationScenario, SimulationRunResult]:
    plan = _plan(planned_rounds)
    scenario = SimulationScenario(master_seed=7)
    result = run_simulation(plan, scenario)
    assert result.ok
    assert result.tournament is not None
    return plan, scenario, result


def test_valid_round_states_have_no_invariants() -> None:
    division = _division()
    assert check_round_invariants(_draft_round(), division) == ()
    assert check_round_invariants(_completed_round(), division) == ()
    assert check_round_invariants(_completed_round(), division, require_completed=True) == ()
    assert check_round_invariants(_started_round_unresolved(), division) == ()
    # A draft with a standalone bye is valid; the bye is already resolved at start.
    draft_bye = Round(
        number=1,
        boards=(Board(1, (P1, P2)),),
        standalone_outcomes=(StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100),),
    )
    assert check_round_invariants(draft_bye, division) == ()
    # A completed round may contain a standalone bye and a board outcome.
    completed_bye = Round(
        number=1,
        boards=(Board(1, (P1, P2), outcome=GameOutcome(100, 90)),),
        standalone_outcomes=(StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100),),
        participants=(P1, P2, P3),
    )
    assert check_round_invariants(completed_bye, _division((P1, P2, P3))) == ()


@pytest.mark.parametrize(
    ("mutator", "expected"),
    [
        (
            lambda r: object.__setattr__(r.boards[0], "number", 0),
            InvariantCode.INVALID_BOARD_NUMBER,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "players", (P1,)),
            InvariantCode.MALFORMED_BOARD,
        ),
        (
            lambda r: object.__setattr__(r.boards[1], "number", 1),
            InvariantCode.DUPLICATE_BOARD_NUMBER,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "players", (P1, P1)),
            InvariantCode.SELF_PAIRING,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "first_player_id", P3),
            InvariantCode.INVALID_FIRST_PLAYER,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "outcome", ByeForfeitOutcome(P3, 100, -100)),
            InvariantCode.INVALID_OUTCOME_PLAYER,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "players", (P1, UNKNOWN)),
            InvariantCode.UNKNOWN_PLAYER,
        ),
        (
            lambda r: object.__setattr__(r.boards[1], "players", (P1, P4)),
            InvariantCode.DUPLICATE_PLAYER_ENTRY,
        ),
        (
            lambda r: object.__setattr__(
                r,
                "standalone_outcomes",
                (StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 100),),
            ),
            InvariantCode.PLAYER_BOARD_AND_STANDALONE,
        ),
        (
            lambda r: object.__setattr__(r, "participants", (P1,)),
            InvariantCode.ENTRY_NOT_PARTICIPANT,
        ),
        (
            lambda r: object.__setattr__(r, "participants", (P1, P2, P3, P4, UNKNOWN)),
            InvariantCode.UNKNOWN_PLAYER,
        ),
        (
            lambda r: object.__setattr__(r, "participants", (P1, P1, P2, P3, P4)),
            InvariantCode.DUPLICATE_PARTICIPANT,
        ),
        (
            lambda r: object.__setattr__(r.boards[0], "outcome", GameOutcome(300, 200)),
            InvariantCode.DRAFT_ROUND_HAS_BOARD_OUTCOME,
        ),
        (
            lambda r: object.__setattr__(r, "number", 0),
            InvariantCode.ROUND_NUMBERING_INVALID,
        ),
    ],
)
def test_each_round_violation_type_is_reported(
    mutator: Callable[[Round], object],
    expected: InvariantCode,
) -> None:
    round_ = _draft_round()
    mutator(round_)
    division = _division()
    violations = check_round_invariants(round_, division)
    assert expected in _codes(violations)


def test_participant_without_entry_and_completed_unresolved_violations() -> None:
    division = _division()
    extra_participant = Round(
        number=1,
        boards=(Board(1, (P1, P2)),),
        participants=(P1, P2, P3),
    )
    violations = check_round_invariants(extra_participant, division)
    assert InvariantCode.PARTICIPANT_WITHOUT_ENTRY in _codes(violations)

    unresolved = _started_round_unresolved()
    completed_violations = check_round_invariants(unresolved, division, require_completed=True)
    codes = _codes(completed_violations)
    assert InvariantCode.COMPLETED_ROUND_UNRESOLVED_PARTICIPANT in codes
    assert InvariantCode.COMPLETED_ROUND_UNRESOLVED_BOARD in codes


def test_round_violation_locations_and_context_are_structured() -> None:
    round_ = _draft_round()
    object.__setattr__(round_.boards[1], "number", 1)
    violations = check_round_invariants(round_, _division(), division_key="open")
    duplicate = next(
        item for item in violations if item.code is InvariantCode.DUPLICATE_BOARD_NUMBER
    )
    assert (duplicate.division_key, duplicate.round_number, duplicate.board_number) == (
        "open",
        1,
        1,
    )
    assert duplicate.context["first_board_number"] == 1
    assert duplicate.message


def test_valid_completed_tournament_and_standings_have_no_invariants() -> None:
    plan, _, result = _completed_run(planned_rounds=2)
    assert result.tournament is not None
    assert result.tournament.status is TournamentStatus.COMPLETED
    division_keys = {division.id: "open" for division in result.tournament.divisions}
    assert (
        check_tournament_invariants(
            result.tournament,
            plan=plan,
            division_keys=division_keys,
            require_completed=True,
            require_pairing_provenance=True,
        )
        == ()
    )
    division = result.tournament.divisions[0]
    check = derive_and_check_standings(result.tournament, division.id, division_key="open")
    assert check.violations == ()
    assert check.standings == calculate_standings(result.tournament, division.id)
    assert check.standings is not None
    assert check_standings_invariants(result.tournament, check.standings, division_key="open") == ()


def test_tournament_round_provenance_plan_and_completion_violations() -> None:
    plan, _, result = _completed_run(planned_rounds=2)
    assert result.tournament is not None
    tournament = result.tournament
    division = tournament.divisions[0]
    base_keys = {division.id: "open"}

    # ROUND_EXCEEDS_PLANNED
    exceeded = _completed_run(planned_rounds=2)[2].tournament
    assert exceeded is not None
    object.__setattr__(exceeded, "planned_rounds", 0)
    codes = _codes(check_tournament_invariants(exceeded, plan=None, division_keys=base_keys))
    assert InvariantCode.ROUND_EXCEEDS_PLANNED in codes

    # MISSING_PAIRING_PROVENANCE
    missing_prov = _completed_run(planned_rounds=2)[2].tournament
    assert missing_prov is not None
    object.__setattr__(missing_prov.divisions[0].rounds[0], "pairing_provenance", None)
    codes = _codes(
        check_tournament_invariants(
            missing_prov,
            plan=None,
            division_keys=base_keys,
            require_pairing_provenance=True,
        )
    )
    assert InvariantCode.MISSING_PAIRING_PROVENANCE in codes

    # PAIRING_PROVENANCE_MISMATCH (ruleset)
    mismatch_prov = _completed_run(planned_rounds=2)[2].tournament
    assert mismatch_prov is not None
    provenance = mismatch_prov.divisions[0].rounds[0].pairing_provenance
    assert provenance is not None
    object.__setattr__(provenance, "ruleset", RulesetRef("other", "1"))
    codes = _codes(check_tournament_invariants(mismatch_prov, plan=None, division_keys=base_keys))
    assert InvariantCode.PAIRING_PROVENANCE_MISMATCH in codes

    # PLAN_TOURNAMENT_MISMATCH
    plan_mismatch = _completed_run(planned_rounds=2)[2].tournament
    assert plan_mismatch is not None
    object.__setattr__(plan_mismatch, "name", "Different")
    codes = _codes(check_tournament_invariants(plan_mismatch, plan=plan, division_keys=base_keys))
    assert InvariantCode.PLAN_TOURNAMENT_MISMATCH in codes

    # MISSING_PLANNED_ROUND
    missing_round = _completed_run(planned_rounds=2)[2].tournament
    assert missing_round is not None
    object.__setattr__(
        missing_round.divisions[0],
        "rounds",
        missing_round.divisions[0].rounds[:1],
    )
    codes = _codes(
        check_tournament_invariants(
            missing_round,
            plan=plan,
            division_keys=base_keys,
            require_completed=True,
        )
    )
    assert InvariantCode.MISSING_PLANNED_ROUND in codes

    # PLANNED_ROUND_NOT_COMPLETED
    incomplete = _completed_run(planned_rounds=2)[2].tournament
    assert incomplete is not None
    round_two = incomplete.divisions[0].rounds[1]
    object.__setattr__(round_two.boards[0], "outcome", None)
    codes = _codes(
        check_tournament_invariants(
            incomplete,
            plan=plan,
            division_keys=base_keys,
            require_completed=True,
        )
    )
    assert InvariantCode.PLANNED_ROUND_NOT_COMPLETED in codes

    # TOURNAMENT_NOT_COMPLETED
    not_completed = _completed_run(planned_rounds=2)[2].tournament
    assert not_completed is not None
    object.__setattr__(not_completed, "status", TournamentStatus.IN_PROGRESS)
    codes = _codes(
        check_tournament_invariants(
            not_completed,
            plan=None,
            division_keys=base_keys,
            require_completed=True,
        )
    )
    assert InvariantCode.TOURNAMENT_NOT_COMPLETED in codes


def test_round_numbering_invalid_across_division_rounds() -> None:
    plan, _, result = _completed_run(planned_rounds=2)
    assert result.tournament is not None
    tournament = result.tournament
    division = tournament.divisions[0]
    object.__setattr__(division, "rounds", tuple(reversed(division.rounds)))
    # Reverse leaves 1,2 sorted by raw tuple order 2,1 -> numbering violation.
    violations = check_tournament_invariants(
        tournament,
        plan=plan,
        division_keys={division.id: "open"},
    )
    assert InvariantCode.ROUND_NUMBERING_INVALID in _codes(violations)


def _standings_fixture() -> tuple[Tournament, Division, DivisionStandings, StandingsRow]:
    _, _, result = _completed_run(planned_rounds=2)
    assert result.tournament is not None
    tournament = result.tournament
    division = tournament.divisions[0]
    standings = calculate_standings(tournament, division.id)
    return tournament, division, standings, standings.rows[0]


def test_standings_derivation_failure_is_structured_violation() -> None:
    tournament, division, _, _ = _standings_fixture()
    object.__setattr__(tournament, "ruleset", RulesetRef("unknown", "1"))
    check = derive_and_check_standings(tournament, division.id, division_key="open")
    assert check.standings is None
    assert InvariantCode.STANDINGS_DERIVATION_FAILED in _codes(check.violations)
    assert (
        check.violations[0].context["error_type"] == "dornkirk.rules.errors.UnsupportedRulesetError"
    )


@pytest.mark.parametrize(
    ("standings_mutator", "expected"),
    [
        (
            lambda s: replace(s, division_name="Wrong"),
            InvariantCode.STANDINGS_METADATA_MISMATCH,
        ),
        (
            lambda s: replace(
                s,
                rows=(
                    *s.rows,
                    replace(s.rows[0], player_id=PlayerId(UUID(int=999))),
                ),
            ),
            InvariantCode.STANDINGS_UNKNOWN_PLAYER,
        ),
        (
            lambda s: replace(s, rows=s.rows[:-1]),
            InvariantCode.STANDINGS_MISSING_PLAYER,
        ),
        (
            lambda s: replace(s, rows=(*s.rows, s.rows[0])),
            InvariantCode.STANDINGS_DUPLICATE_PLAYER,
        ),
        (
            lambda s: replace(
                s,
                rows=(replace(s.rows[0], wins=-1), *s.rows[1:]),
            ),
            InvariantCode.STANDINGS_NEGATIVE_COUNT,
        ),
        (
            lambda s: replace(
                s,
                rows=(
                    replace(s.rows[0], draws=s.rows[0].draws + 1),
                    *s.rows[1:],
                ),
            ),
            InvariantCode.STANDINGS_OUTCOME_COUNTS_INCONSISTENT,
        ),
        (
            lambda s: replace(
                s,
                rows=(
                    replace(
                        s.rows[0],
                        games_played=s.rows[0].games_played + 1,
                    ),
                    *s.rows[1:],
                ),
            ),
            InvariantCode.STANDINGS_GAME_COUNT_INCONSISTENT,
        ),
        (
            lambda s: replace(
                s,
                rows=(
                    replace(
                        s.rows[0],
                        points_half_units=s.rows[0].points_half_units + 1,
                    ),
                    *s.rows[1:],
                ),
            ),
            InvariantCode.STANDINGS_POINTS_INCONSISTENT,
        ),
        (
            lambda s: replace(
                s,
                rows=(
                    replace(s.rows[0], spread=s.rows[0].spread + 1),
                    *s.rows[1:],
                ),
            ),
            InvariantCode.STANDINGS_SPREAD_INCONSISTENT,
        ),
    ],
)
def test_each_standings_violation_type_is_reported(
    standings_mutator: Callable[[DivisionStandings], DivisionStandings],
    expected: InvariantCode,
) -> None:
    tournament, _, standings, _ = _standings_fixture()
    mutated = standings_mutator(standings)
    violations = check_standings_invariants(tournament, mutated, division_key="open")
    assert expected in _codes(violations)


def test_standings_violation_location_and_context() -> None:
    tournament, _, standings, _ = _standings_fixture()
    mutated = replace(
        standings,
        rows=(replace(standings.rows[0], spread=standings.rows[0].spread + 1), *standings.rows[1:]),
    )
    violations = check_standings_invariants(tournament, mutated, division_key="open")
    violation = next(
        item for item in violations if item.code is InvariantCode.STANDINGS_SPREAD_INCONSISTENT
    )
    assert violation.division_key == "open"
    assert violation.round_number is None
    assert violation.context["player_id"] == str(standings.rows[0].player_id)


def test_unknown_division_standings_is_metadata_mismatch() -> None:
    tournament, _, standings, _ = _standings_fixture()
    unknown = replace(standings, division_id=DivisionId(UUID(int=123456)))
    violations = check_standings_invariants(tournament, unknown, division_key="open")
    assert InvariantCode.STANDINGS_METADATA_MISMATCH in _codes(violations)


def test_invariant_check_handles_mutation_helpers_without_bare_asserts() -> None:
    # Exercise a valid tournament constructed explicitly to ensure the checker
    # also works outside the runner fixture.
    division = _division(rounds=(_completed_round(),))
    tournament = Tournament(
        id=TournamentId(UUID(int=1)),
        name="Explicit",
        ruleset=RULESET,
        planned_rounds=1,
        status=TournamentStatus.COMPLETED,
        divisions=(division,),
    )
    provenance = PairingProvenance(
        ruleset=RULESET,
        strategy_identifier="round_robin",
        strategy_version="1",
        input_snapshot="{}",
    )
    object.__setattr__(tournament.divisions[0].rounds[0], "pairing_provenance", provenance)
    assert check_tournament_invariants(tournament, require_completed=True) == ()
