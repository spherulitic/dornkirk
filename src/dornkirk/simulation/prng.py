"""Stable, standard-library-only PRNG for simulation dummy results.

This is a small, pinned SplitMix64 implementation independent of Python's
``random`` module, hash randomization, the clock, and the filesystem.

Algorithm specification (simulation PRNG version 1):

* State is a 64-bit SplitMix64 generator. The explicit integer seed is reduced
  modulo ``2**64`` by taking its unsigned 64-bit residue (``seed & MASK_64``):
  negative seeds use their two's-complement residue, so ``-1`` is equivalent to
  ``2**64 - 1`` and seeds differing by a multiple of ``2**64`` are equivalent.
* Each ``next_u64`` call advances the state by the golden-ratio gamma constant
  ``0x9E3779B97F4A7C15`` modulo ``2**64`` and applies the standard SplitMix64
  xor-shift/multiply finalizer with constants ``0xBF58476D1CE4E5B9`` and
  ``0x94D049BB133111EB``.
* Bounded integers in ``[0, bound)`` use rejection sampling over a bitmask of
  ``(bound - 1).bit_length()`` bits, discarding candidates ``>= bound``. No
  modulo bias is introduced. A bound of 1 consumes no stream output.
"""

PRNG_VERSION = 1
MASK_64 = (1 << 64) - 1
_GAMMA = 0x9E3779B97F4A7C15
_MIX_1 = 0xBF58476D1CE4E5B9
_MIX_2 = 0x94D049BB133111EB


class SimulationRandom:
    """Pinned deterministic SplitMix64 stream used by simulation generation."""

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("seed must be an integer")
        self._state = seed & MASK_64

    def next_u64(self) -> int:
        """Return the next unsigned 64-bit integer from the stable stream."""

        self._state = (self._state + _GAMMA) & MASK_64
        value = self._state
        value = ((value ^ (value >> 30)) * _MIX_1) & MASK_64
        value = ((value ^ (value >> 27)) * _MIX_2) & MASK_64
        return (value ^ (value >> 31)) & MASK_64

    def random_below(self, bound: int) -> int:
        """Return an unbiased integer in ``[0, bound)`` using rejection sampling."""

        if isinstance(bound, bool) or not isinstance(bound, int):
            raise TypeError("bound must be an integer")
        if bound <= 0:
            raise ValueError("bound must be positive")
        if bound == 1:
            return 0
        mask = (1 << (bound - 1).bit_length()) - 1
        while True:
            candidate = self.next_u64() & mask
            if candidate < bound:
                return candidate
