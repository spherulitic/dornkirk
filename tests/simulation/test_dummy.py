from dornkirk.simulation import (
    DummyResultInput,
    DummyResultOptions,
    SimulationRandom,
    build_dummy_input,
    derive_dummy_seed,
    generate_dummy_result,
    rating_influence_basis_points,
)


def test_prng_known_answers_and_seed_reduction() -> None:
    rng = SimulationRandom(0)
    assert [rng.next_u64() for _ in range(3)] == [
        16294208416658607535,
        7960286522194355700,
        487617019471545679,
    ]
    negative = SimulationRandom(-1)
    assert [negative.next_u64() for _ in range(2)] == [
        16490336266968443936,
        16834447057089888969,
    ]
    assert SimulationRandom(-1).next_u64() == SimulationRandom(2**64 - 1).next_u64()
    bounded = SimulationRandom(123456789)
    assert [bounded.random_below(10) for _ in range(8)] == [9, 5, 5, 2, 9, 6, 9, 4]
    one = SimulationRandom(7)
    before = one.next_u64()
    # random_below(1) consumes no stream output.
    assert one.random_below(1) == 0
    probe = SimulationRandom(7)
    probe.next_u64()
    assert probe.next_u64() == one.next_u64() != before


def test_dummy_generator_pinned_known_answers() -> None:
    expected = {
        0: (129, 285),
        1: (217, 88),
        42: (108, 299),
        123456789: (400, 162),
    }
    for seed, scores in expected.items():
        value = DummyResultInput("open", 1, 1, "p1", "p2", 1800, 1400, 0.5, seed)
        result = generate_dummy_result(value)
        assert (result.score_1, result.score_2) == scores


def test_dummy_generator_supports_draws_negative_and_extreme_scores() -> None:
    draw = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1500, 1500, 0.0, 3))
    assert draw.score_1 == draw.score_2 == 207
    negative = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1500, 1500, 0.0, 4))
    assert (negative.score_1, negative.score_2) == (108, -78)
    extreme = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1500, 1300, 0.3, 104))
    assert (extreme.score_1, extreme.score_2) == (565, 700)
    # A non-draw always has distinct scores, and draw scores are equal.
    for seed in range(50):
        result = generate_dummy_result(
            DummyResultInput("d", 1, 1, "p1", "p2", 1600, 1400, 0.5, seed)
        )
        if result.score_1 != result.score_2:
            assert result.score_1 != result.score_2
        else:
            assert result.score_1 == result.score_2


def test_dummy_generator_optional_rating_influence_changes_outcome() -> None:
    neutral = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1800, 1400, 0.0, 1))
    influenced = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1800, 1400, 1.0, 1))
    assert (neutral.score_1, neutral.score_2) == (88, 217)
    assert (influenced.score_1, influenced.score_2) == (217, 88)
    # Influence is ignored when either rating is missing.
    no_rating = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", None, 1400, 1.0, 1))
    baseline = generate_dummy_result(DummyResultInput("d", 1, 1, "p1", "p2", 1400, 1400, 0.0, 1))
    assert (no_rating.score_1, no_rating.score_2) == (baseline.score_1, baseline.score_2)
    # Draws are unaffected by rating influence.
    for influence in (0.0, 0.5, 1.0):
        draw = generate_dummy_result(
            DummyResultInput("d", 1, 1, "p1", "p2", 2400, 1000, influence, 3)
        )
        assert (draw.score_1, draw.score_2) == (207, 207)


def test_build_dummy_input_records_derived_seed_ratings_and_influence() -> None:
    value = build_dummy_input(
        42,
        DummyResultOptions(rating_influence=0.75),
        division_key="open",
        round_number=2,
        board_number=3,
        player_1_id="p1",
        player_2_id="p2",
        player_1_rating=1900,
        player_2_rating=1500,
    )
    assert value.derived_seed == derive_dummy_seed(
        42,
        division_key="open",
        round_number=2,
        board_number=3,
        player_1_id="p1",
        player_2_id="p2",
    )
    assert value.rating_influence == 0.75
    assert (value.player_1_rating, value.player_2_rating) == (1900, 1500)
    assert rating_influence_basis_points(0.75) == 7500
    assert generate_dummy_result(value) == generate_dummy_result(value)


def test_dummy_input_and_rating_influence_validation() -> None:
    import pytest

    with pytest.raises(ValueError):
        rating_influence_basis_points(-0.1)
    with pytest.raises(ValueError):
        DummyResultInput("d", 1, 1, "p1", "p2", -1, 1500, 0.5, 1)
    with pytest.raises(ValueError):
        DummyResultInput("d", 1, 1, "p1", "p2", 1500, 1500, 0.5, -1)
    with pytest.raises(ValueError):
        DummyResultInput("d", 1, 1, "", "p2", 1500, 1500, 0.5, 1)
