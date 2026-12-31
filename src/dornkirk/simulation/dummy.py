"""Deterministic dummy game-result generation for simulations.

Algorithm specification (dummy result version 1, paired with simulation PRNG
version 1 and seed derivation version 1):

1. ``derived_seed = derive_seed(master_seed, "dummy-result", division_key,
   round_number, board_number, player_1_id, player_2_id)``.
2. Create ``SimulationRandom(derived_seed)``.
3. Draw ``draw_roll = rng.random_below(100)``. If ``draw_roll < 10`` the game
   is a draw: draw one signed score ``s = rng.random_below(751) - 50``
   (range ``-50..700``) and return ``(s, s)``. Draws consume no further stream
   values and are unaffected by rating influence.
4. Otherwise draw ``win_roll = rng.random_below(10000)``.
5. Compute rating influence in basis points:
   ``influence_bp = round(rating_influence * 10000)``. If both player ratings
   are present, ``rating_diff = rating_1 - rating_2``; otherwise the
   difference is zero. The player-1 win-probability bias is
   ``bias_bp = (rating_diff * influence_bp) // 1000`` (Python floor division)
   clamped to ``[-4000, 4000]``. Player 1 wins when
   ``win_roll < 5000 + bias_bp``.
6. Draw ``winner_score = rng.random_below(751) - 50`` (range ``-50..700``) and
   ``margin = 1 + rng.random_below(300)`` (range ``1..300``). The loser score
   is ``winner_score - margin``. Return the scores aligned with the board's
   ``(player_1, player_2)`` order.

The result set therefore includes ordinary wins, draws, negative scores, and
edge scores at ``700``. All decisions use only the pinned PRNG stream and
integer arithmetic after the documented fixed-point conversion of the rating
influence option.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from dornkirk.simulation.prng import SimulationRandom
from dornkirk.simulation.scenario import DummyResultOptions
from dornkirk.simulation.seeds import DUMMY_RESULT_SEED_PURPOSE, derive_seed

DUMMY_ALGORITHM_VERSION = 1
_DRAW_ROLL_BOUND = 100
_DRAW_THRESHOLD = 10
_WIN_ROLL_BOUND = 10000
_SCORE_BOUND = 751
_SCORE_OFFSET = 50
_MARGIN_BOUND = 300
_RATING_INFLUENCE_SCALE = 1000
_MAX_RATING_BIAS_BP = 4000


def derive_dummy_seed(
    master_seed: int,
    *,
    division_key: str,
    round_number: int,
    board_number: int,
    player_1_id: str,
    player_2_id: str,
) -> int:
    """Derive the pinned per-board dummy result seed."""

    return derive_seed(
        master_seed,
        DUMMY_RESULT_SEED_PURPOSE,
        division_key,
        round_number,
        board_number,
        player_1_id,
        player_2_id,
    )


def rating_influence_basis_points(rating_influence: float) -> int:
    """Convert the scenario influence option to exact integer basis points."""

    if isinstance(rating_influence, bool) or not isinstance(rating_influence, (int, float)):
        raise TypeError("rating_influence must be a number")
    value = float(rating_influence)
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise ValueError("rating_influence must be between 0.0 and 1.0")
    return round(value * 10000)


@dataclass(frozen=True, slots=True)
class DummyResultInput:
    """Recorded inputs used to generate one deterministic dummy board result.

    The runner records these values in the run result so any dummy result can
    be reproduced from the scenario master seed and this input record.
    """

    division_key: str
    round_number: int
    board_number: int
    player_1_id: str
    player_2_id: str
    player_1_rating: int | None
    player_2_rating: int | None
    rating_influence: float
    derived_seed: int

    def __post_init__(self) -> None:
        if not self.division_key.strip():
            raise ValueError("division_key must not be empty")
        for field_name in ("round_number", "board_number"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")
        if not self.player_1_id.strip() or not self.player_2_id.strip():
            raise ValueError("player ids must not be empty")
        for field_name in ("player_1_rating", "player_2_rating"):
            rating = getattr(self, field_name)
            if rating is not None and (
                isinstance(rating, bool) or not isinstance(rating, int) or rating < 0
            ):
                raise ValueError(f"{field_name} must be a non-negative integer or None")
        rating_influence_basis_points(self.rating_influence)
        if (
            isinstance(self.derived_seed, bool)
            or not isinstance(self.derived_seed, int)
            or self.derived_seed < 0
        ):
            raise ValueError("derived_seed must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class DummyGameResult:
    """Scores of one generated deterministic game aligned with board players."""

    score_1: int
    score_2: int


def build_dummy_input(
    master_seed: int,
    options: DummyResultOptions,
    *,
    division_key: str,
    round_number: int,
    board_number: int,
    player_1_id: str,
    player_2_id: str,
    player_1_rating: int | None,
    player_2_rating: int | None,
) -> DummyResultInput:
    """Build the recorded input and derived seed for one dummy board."""

    derived_seed = derive_dummy_seed(
        master_seed,
        division_key=division_key,
        round_number=round_number,
        board_number=board_number,
        player_1_id=player_1_id,
        player_2_id=player_2_id,
    )
    return DummyResultInput(
        division_key=division_key,
        round_number=round_number,
        board_number=board_number,
        player_1_id=player_1_id,
        player_2_id=player_2_id,
        player_1_rating=player_1_rating,
        player_2_rating=player_2_rating,
        rating_influence=options.rating_influence,
        derived_seed=derived_seed,
    )


def generate_dummy_result(value: DummyResultInput) -> DummyGameResult:
    """Generate pinned deterministic scores for a recorded dummy board input."""

    rng = SimulationRandom(value.derived_seed)
    if rng.random_below(_DRAW_ROLL_BOUND) < _DRAW_THRESHOLD:
        draw_score = rng.random_below(_SCORE_BOUND) - _SCORE_OFFSET
        return DummyGameResult(draw_score, draw_score)

    win_roll = rng.random_below(_WIN_ROLL_BOUND)
    if value.player_1_rating is not None and value.player_2_rating is not None:
        rating_diff = value.player_1_rating - value.player_2_rating
    else:
        rating_diff = 0
    influence_bp = rating_influence_basis_points(value.rating_influence)
    bias_bp = (rating_diff * influence_bp) // _RATING_INFLUENCE_SCALE
    if bias_bp > _MAX_RATING_BIAS_BP:
        bias_bp = _MAX_RATING_BIAS_BP
    elif bias_bp < -_MAX_RATING_BIAS_BP:
        bias_bp = -_MAX_RATING_BIAS_BP
    player_1_wins = win_roll < (_WIN_ROLL_BOUND // 2) + bias_bp

    winner_score = rng.random_below(_SCORE_BOUND) - _SCORE_OFFSET
    margin = 1 + rng.random_below(_MARGIN_BOUND)
    loser_score = winner_score - margin
    if player_1_wins:
        return DummyGameResult(winner_score, loser_score)
    return DummyGameResult(loser_score, winner_score)
