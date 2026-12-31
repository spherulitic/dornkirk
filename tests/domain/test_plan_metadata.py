import hashlib
import json
from dataclasses import FrozenInstanceError, replace
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    DivisionPairingSchedule,
    GameOutcome,
    InvalidValueError,
    PairingProvenance,
    Player,
    PlayerId,
    PreparedPlan,
    RoundPairingPolicy,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
DIV_B = DivisionId(UUID(int=3))
P1 = PlayerId(UUID(int=4))
P2 = PlayerId(UUID(int=5))
P3 = PlayerId(UUID(int=6))
P4 = PlayerId(UUID(int=7))
P5 = PlayerId(UUID(int=8))
P6 = PlayerId(UUID(int=9))
P7 = PlayerId(UUID(int=10))
RULESET = RulesetRef("wespa", "0.1")
PLAN_JSON = '{"plan_version":1,"tournament":{"name":"Spring Open"}}'
PLAN_DIGEST = hashlib.sha256(PLAN_JSON.encode("utf-8")).hexdigest()


def _prepared_plan() -> PreparedPlan:
    return PreparedPlan.create(
        plan_version=1,
        canonical_json=PLAN_JSON,
        player_ids_by_key={
            "alice": P1,
            "bob": P2,
            "cara": P3,
            "dan": P4,
            "eve": P5,
            "frank": P6,
            "gia": P7,
        },
        division_ids_by_key={"open": DIV_A, "intermediate": DIV_B},
    )


def _policy(round_number: int = 1) -> RoundPairingPolicy:
    return RoundPairingPolicy(round_number, "round_robin", "1", "{}")


def _prepared_tournament() -> Tournament:
    open_division = Division(
        DIV_A,
        "Open",
        (
            Player(P1, 1, confirmed_player("Alice", "W1", 1800, "USA")),
            Player(P2, 2, confirmed_player("Bob", "W2", 1700, "GBR")),
            Player(P3, 3, confirmed_player("Cara", "W3")),
            Player(P4, 4, confirmed_player("Dan", "W4")),
        ),
    )
    intermediate = Division(
        DIV_B,
        "Intermediate",
        (
            Player(P5, 1, confirmed_player("Eve", "W5")),
            Player(P6, 2, confirmed_player("Frank", "W6")),
            Player(P7, 3, confirmed_player("Gia", "W7")),
        ),
    )
    schedules = (
        DivisionPairingSchedule(DIV_A, (_policy(2), _policy(1))),
        DivisionPairingSchedule(DIV_B, (_policy(1), _policy(2))),
    )
    return Tournament(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        divisions=(open_division, intermediate),
        prepared_plan=_prepared_plan(),
        pairing_schedule=schedules,
    )


def _prepared_plan_with_two_players() -> PreparedPlan:
    return PreparedPlan(
        plan_version=1,
        canonical_json=PLAN_JSON,
        digest=PLAN_DIGEST,
        player_ids_by_key={"alice": P1, "bob": P2},
        division_ids_by_key={"open": DIV_A, "intermediate": DIV_B},
    )


def test_prepared_plan_validates_and_freezes_digest_and_mappings() -> None:
    plan = _prepared_plan_with_two_players()
    assert plan.digest == PLAN_DIGEST
    assert tuple(plan.player_ids_by_key) == ("alice", "bob")
    assert tuple(plan.division_ids_by_key) == ("intermediate", "open")
    assert hash(plan) == hash(_prepared_plan_with_two_players())

    with pytest.raises(TypeError):
        plan.player_ids_by_key["alice"] = P3  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        plan.digest = "0" * 64  # type: ignore[misc]


@pytest.mark.parametrize("version", [0, -1, True, "1"])
def test_prepared_plan_rejects_invalid_version(version: object) -> None:
    with pytest.raises(InvalidValueError, match="plan_version"):
        PreparedPlan(
            plan_version=version,  # type: ignore[arg-type]
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={"alice": P1},
        )


@pytest.mark.parametrize(
    ("canonical_json", "digest"),
    [
        ("", PLAN_DIGEST),
        ("[]", hashlib.sha256(b"[]").hexdigest()),
        ("{not-json", PLAN_DIGEST),
        (PLAN_JSON, "0" * 64),
        (PLAN_JSON, "A" * 64),
        (PLAN_JSON, "too-short"),
    ],
)
def test_prepared_plan_rejects_invalid_json_and_digest(canonical_json: str, digest: str) -> None:
    with pytest.raises(InvalidValueError):
        PreparedPlan(
            plan_version=1,
            canonical_json=canonical_json,
            digest=digest,
            player_ids_by_key={"alice": P1},
        )


def test_prepared_plan_rejects_bad_mappings() -> None:
    with pytest.raises(InvalidValueError, match="player_ids_by_key"):
        PreparedPlan(
            plan_version=1,
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={},
        )
    with pytest.raises(InvalidValueError, match="player_ids_by_key"):
        PreparedPlan(
            plan_version=1,
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={" ": P1},
        )
    with pytest.raises(InvalidValueError, match="player_ids_by_key"):
        PreparedPlan(
            plan_version=1,
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={"alice": DIV_A},  # type: ignore[dict-item]
        )
    with pytest.raises(InvalidValueError, match="unique"):
        PreparedPlan(
            plan_version=1,
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={"alice": P1, "bob": P1},
        )
    with pytest.raises(InvalidValueError, match="division_ids_by_key"):
        PreparedPlan(
            plan_version=1,
            canonical_json=PLAN_JSON,
            digest=PLAN_DIGEST,
            player_ids_by_key={"alice": P1},
            division_ids_by_key={"open": P1},  # type: ignore[dict-item]
        )


def test_round_pairing_policy_validates_and_canonicalizes_options() -> None:
    policy = RoundPairingPolicy(2, "seeded_random", "1", ' {"seed": 42, "extra": [1, 2]} ')
    assert policy.options_json == '{"extra":[1,2],"seed":42}'

    for round_number in (0, -1, True, "1"):
        with pytest.raises(InvalidValueError, match="round_number"):
            RoundPairingPolicy(round_number, "manual", "1", "{}")  # type: ignore[arg-type]
    with pytest.raises(InvalidValueError, match="strategy_identifier"):
        RoundPairingPolicy(1, "   ", "1", "{}")
    with pytest.raises(InvalidValueError, match="strategy_version"):
        RoundPairingPolicy(1, "manual", "", "{}")
    for bad_json in ("", "[]", "{bad", '{"x": NaN}', '"string"'):
        with pytest.raises(InvalidValueError, match="options_json"):
            RoundPairingPolicy(1, "manual", "1", bad_json)


def test_division_pairing_schedule_sorts_rounds_and_rejects_duplicates() -> None:
    schedule = DivisionPairingSchedule(DIV_A, (_policy(2), _policy(1)))
    assert [policy.round_number for policy in schedule.rounds] == [1, 2]
    assert schedule.policy_for(1) == _policy(1)
    assert schedule.policy_for(3) is None

    with pytest.raises(InvalidValueError, match="division_id"):
        DivisionPairingSchedule(TOURNAMENT_ID, ())  # type: ignore[arg-type]
    with pytest.raises(InvalidValueError, match="more than once"):
        DivisionPairingSchedule(DIV_A, (_policy(1), _policy(1)))


def test_tournament_validates_plan_and_schedule_consistency() -> None:
    tournament = _prepared_tournament()
    assert [schedule.division_id for schedule in tournament.pairing_schedule] == [DIV_A, DIV_B]
    assert tournament.prepared_plan == _prepared_plan()

    with pytest.raises(InvalidValueError, match="prepared_plan"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=2,
            prepared_plan="not a plan",  # type: ignore[arg-type]
        )
    with pytest.raises(InvalidValueError, match="missing division"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=2,
            divisions=(Division(DIV_A, "Open"),),
            pairing_schedule=(DivisionPairingSchedule(DIV_B, (_policy(1),)),),
        )
    with pytest.raises(InvalidValueError, match="DivisionPairingSchedule"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=2,
            divisions=(Division(DIV_A, "Open"),),
            pairing_schedule=(_policy(1),),  # type: ignore[arg-type]
        )


def test_removing_division_cleans_schedule_but_preserves_provenance() -> None:
    tournament = Tournament(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        divisions=(
            Division(DIV_A, "Open", (Player(P1, 1, confirmed_player("Alice")),)),
            Division(DIV_B, "Empty"),
        ),
        prepared_plan=_prepared_plan(),
        pairing_schedule=(
            DivisionPairingSchedule(DIV_A, (_policy(1),)),
            DivisionPairingSchedule(DIV_B, (_policy(1),)),
        ),
    )
    updated = tournament.remove_division(DIV_B)

    assert updated.prepared_plan == tournament.prepared_plan
    assert updated.pairing_schedule == (DivisionPairingSchedule(DIV_A, (_policy(1),)),)
    assert updated.state_version == tournament.state_version + 1


def test_adding_division_after_prepare_has_no_schedule_and_preserves_metadata() -> None:
    tournament = _prepared_tournament()
    new_id = DivisionId(UUID(int=99))
    updated = tournament.add_division(new_id, "Novice")

    assert updated.prepared_plan == tournament.prepared_plan
    assert updated.pairing_schedule == tournament.pairing_schedule
    assert all(entry.division_id != new_id for entry in updated.pairing_schedule)


def test_setup_operations_preserve_plan_provenance_and_schedule() -> None:
    tournament = _prepared_tournament()
    prepared = tournament.prepared_plan
    schedule = tournament.pairing_schedule
    assert prepared is not None

    tournament = tournament.reconfigure(name="Autumn Open", planned_rounds=2)
    tournament = tournament.rename_division(DIV_A, "Premier")
    tournament = tournament.reorder_divisions((DIV_B, DIV_A))
    tournament = tournament.add_player(DIV_A, PlayerId(UUID(int=20)), 5, confirmed_player("Erin"))
    tournament = tournament.update_player(P1, confirmed_player("Alice Smith"))
    tournament = tournament.move_player(P2, DIV_B, 4)
    tournament = tournament.renumber_player(P1, 6)
    tournament = tournament.remove_player(P3)

    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule
    assert tournament.prepared_plan is not None
    assert tournament.prepared_plan.player_ids_by_key["cara"] == P3


def test_lifecycle_round_and_event_operations_preserve_metadata() -> None:
    tournament = _prepared_tournament()
    prepared = tournament.prepared_plan
    schedule = tournament.pairing_schedule
    tournament = tournament.start()

    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4)),
        ),
    )
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    tournament = tournament.record_no_show(DIV_A, 1, 2, P4)
    tournament = tournament.correct_game_result(DIV_A, 1, 1, 410, 340)
    tournament = tournament.correct_bye_forfeit_spread(DIV_A, 1, 2, bye_spread=50)
    tournament = tournament.repair_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1, outcome=GameOutcome(410, 340)),
            Board(2, (P3, P4)),
        ),
    )
    tournament = tournament.record_no_show(DIV_A, 1, 2, P4)
    tournament = tournament.replace_no_show_with_game(DIV_A, 1, 2, 350, 360)
    tournament = tournament.replace_game_with_no_show(DIV_A, 1, 2, P3)
    tournament = tournament.withdraw_player(P3)
    tournament = tournament.reinstate_player(P3)
    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule

    tournament = tournament.create_round(DIV_B)
    tournament = tournament.set_draft_round(
        DIV_B,
        1,
        (Board(1, (P5, P6)),),
        (StandaloneOutcome(P7, StandaloneOutcomeKind.BYE, 100),),
    )
    tournament = tournament.start_round(DIV_B, 1)
    tournament = tournament.record_game_result(DIV_B, 1, 1, 400, 300)
    tournament = tournament.correct_standalone_outcome_spread(DIV_B, 1, P7, 90)
    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule


def test_copy_and_equality_preserve_plan_metadata() -> None:
    tournament = _prepared_tournament()
    copied = replace(tournament)
    assert copied == tournament
    assert copied.prepared_plan is tournament.prepared_plan
    assert copied.pairing_schedule == tournament.pairing_schedule
    assert copied.status is TournamentStatus.SETUP


def test_granular_draft_operations_preserve_plan_metadata() -> None:
    tournament = _prepared_tournament()
    prepared = tournament.prepared_plan
    schedule = tournament.pairing_schedule
    tournament = tournament.start().create_round(DIV_A)
    tournament = tournament.add_draft_board(
        DIV_A,
        1,
        1,
        P1,
        P2,
        first_player_id=P1,
    )
    tournament = tournament.set_draft_board_players(DIV_A, 1, 1, P3, P4)
    tournament = tournament.set_draft_board_number(DIV_A, 1, 1, 2)
    tournament = tournament.set_draft_board_first_player(DIV_A, 1, 2, P3)
    tournament = tournament.add_draft_standalone_outcome(
        DIV_A,
        1,
        P1,
        StandaloneOutcomeKind.BYE,
    )
    tournament = tournament.remove_draft_board(DIV_A, 1, 2)
    tournament = tournament.remove_draft_standalone_outcome(DIV_A, 1, P1)
    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule

    paired = tournament.create_round(DIV_B).set_paired_draft_round(
        DIV_B,
        1,
        (Board(1, (P5, P6)),),
        (StandaloneOutcome(P7, StandaloneOutcomeKind.BYE, 100),),
        PairingProvenance(
            ruleset=RULESET,
            strategy_identifier="manual",
            strategy_version="1",
            input_snapshot="{}",
            seed=None,
        ),
    )
    assert paired.prepared_plan == prepared
    assert paired.pairing_schedule == schedule


def test_complete_and_reopen_preserve_plan_metadata() -> None:
    player = Player(P1, 1, confirmed_player("Alice"))
    tournament = Tournament(
        id=TOURNAMENT_ID,
        name="Single Player Open",
        ruleset=RULESET,
        planned_rounds=1,
        divisions=(Division(DIV_A, "Open", (player,)),),
        prepared_plan=_prepared_plan(),
        pairing_schedule=(DivisionPairingSchedule(DIV_A, (_policy(1),)),),
    )
    prepared = tournament.prepared_plan
    schedule = tournament.pairing_schedule
    tournament = tournament.start().create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (),
        (StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 100),),
    )
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.complete()
    assert tournament.status is TournamentStatus.COMPLETED
    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule
    tournament = tournament.reopen()
    assert tournament.status is TournamentStatus.IN_PROGRESS
    assert tournament.prepared_plan == prepared
    assert tournament.pairing_schedule == schedule


def test_round_pairing_policy_as_of_and_canonical_wrapper_helpers() -> None:
    from dornkirk.domain import (
        SCHEDULE_POLICY_WRAPPER_KEY,
        decode_schedule_policy_options,
        encode_schedule_policy_options,
    )

    plain = encode_schedule_policy_options(' {"seed": 42} ', None)
    assert plain == '{"seed":42}'
    assert decode_schedule_policy_options(plain) == ('{"seed":42}', None)

    wrapped = encode_schedule_policy_options(' {"seed": 42} ', 2)
    payload = json.loads(wrapped)
    assert payload == {
        SCHEDULE_POLICY_WRAPPER_KEY: {
            "as_of_round": 2,
            "options": {"seed": 42},
            "version": 1,
        }
    }
    assert decode_schedule_policy_options(wrapped) == ('{"seed":42}', 2)
    assert encode_schedule_policy_options('{"seed":42}', 2) == wrapped

    policy = RoundPairingPolicy(3, "swiss", "1", '{"allowed_repeats":1}', as_of_round=2)
    assert policy.as_of_round == 2
    assert policy == RoundPairingPolicy(
        3,
        "swiss",
        "1",
        '{"allowed_repeats":1}',
        as_of_round=2,
    )
    assert hash(policy) == hash(
        RoundPairingPolicy(
            3,
            "swiss",
            "1",
            '{"allowed_repeats":1}',
            as_of_round=2,
        )
    )

    for bad_as_of in (-1, True, "2"):
        with pytest.raises(InvalidValueError, match="as_of_round"):
            RoundPairingPolicy(1, "swiss", "1", "{}", as_of_round=bad_as_of)  # type: ignore[arg-type]

    for raw in (
        '{"$dornkirk_schedule_policy":{"version":2,"as_of_round":1,"options":{}}}',
        '{"$dornkirk_schedule_policy":{"version":1,"as_of_round":-1,"options":{}}}',
        '{"$dornkirk_schedule_policy":{"version":1,"as_of_round":1,"options":[]}}',
        '{"$dornkirk_schedule_policy":{"version":1,"as_of_round":1,"options":{},"extra":1}}',
        '{"$dornkirk_schedule_policy":{},"other":true}',
    ):
        with pytest.raises(InvalidValueError, match="options_json"):
            decode_schedule_policy_options(raw)
