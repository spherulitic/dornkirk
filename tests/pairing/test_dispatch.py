from dornkirk.pairing import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    DiagnosticCode,
    ManualBoard,
    ManualOptions,
    PairingFailure,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    StrategyRef,
    pair,
    registered_strategies,
)


def _players(count: int = 3) -> tuple[PairingPlayer, ...]:
    return tuple(PairingPlayer(f"p{index}", index) for index in range(1, count + 1))


def _request(
    *,
    strategy: StrategyRef,
    options: ManualOptions | SeededRandomOptions | RoundRobinOptions,
    seed: int | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=_players(),
        strategy=strategy,
        options=options,
        seed=seed,
    )


def test_all_builtin_strategies_work_through_one_dispatch_call_site() -> None:
    requests = (
        _request(
            strategy=MANUAL_STRATEGY,
            options=ManualOptions(
                boards=(ManualBoard(("p1", "p2"), "p2"),),
                byes=("p3",),
            ),
        ),
        _request(
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=42,
        ),
        _request(
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
        ),
    )
    for request in requests:
        outcome = pair(request)
        assert isinstance(outcome, PairingResult)
    assert tuple(item.identifier for item in registered_strategies()) == (
        "king_of_the_hill",
        "manual",
        "quartile",
        "queen_of_the_hill",
        "round_robin",
        "seeded_random",
        "swiss",
    )


def test_unknown_strategy_identifier_has_actionable_diagnostic() -> None:
    request = _request(
        strategy=StrategyRef("nonexistent", "1"),
        options=ManualOptions(),
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingFailure)
    diagnostic = outcome.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY
    assert diagnostic.context["strategy"] == "nonexistent"
    assert diagnostic.context["version"] == "1"
    assert diagnostic.context["supported_strategies"] == (
        "king_of_the_hill",
        "manual",
        "quartile",
        "queen_of_the_hill",
        "round_robin",
        "seeded_random",
        "swiss",
    )
    assert "nonexistent" in diagnostic.message


def test_unsupported_strategy_version_has_actionable_diagnostic() -> None:
    request = _request(
        strategy=StrategyRef("manual", "2"),
        options=ManualOptions(),
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingFailure)
    diagnostic = outcome.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY_VERSION
    assert diagnostic.context["strategy"] == "manual"
    assert diagnostic.context["version"] == "2"
    assert diagnostic.context["supported_versions"] == ("1",)
    assert "manual" in diagnostic.message


def test_strategy_option_mismatches_are_diagnosed_not_ignored() -> None:
    cases = (
        (
            MANUAL_STRATEGY,
            SeededRandomOptions(),
            "ManualOptions",
            "SeededRandomOptions",
        ),
        (
            SEEDED_RANDOM_STRATEGY,
            RoundRobinOptions(),
            "SeededRandomOptions",
            "RoundRobinOptions",
        ),
        (
            ROUND_ROBIN_STRATEGY,
            ManualOptions(),
            "RoundRobinOptions",
            "ManualOptions",
        ),
    )
    for strategy, options, expected, actual in cases:
        outcome = pair(_request(strategy=strategy, options=options, seed=1))
        assert isinstance(outcome, PairingFailure)
        diagnostic = outcome.diagnostics[0]
        assert diagnostic.code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
        assert diagnostic.context["expected_options"] == expected
        assert diagnostic.context["actual_options"] == actual
        assert diagnostic.context["strategy"] == strategy.identifier


def test_request_validation_runs_through_dispatch_before_drawing() -> None:
    request = PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=(PairingPlayer("p1", 1), PairingPlayer("p1", 2)),
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(),
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingFailure)
    assert {item.code for item in outcome.diagnostics} == {DiagnosticCode.DUPLICATE_REQUEST_PLAYER}


def test_invalid_seed_type_fails_with_structured_diagnostic() -> None:
    request = _request(
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=True,
    )
    outcome = pair(request)
    assert isinstance(outcome, PairingFailure)
    assert {item.code for item in outcome.diagnostics} == {DiagnosticCode.INVALID_SEED}
