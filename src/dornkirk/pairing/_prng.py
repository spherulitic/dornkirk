"""Stable, standard-library-only deterministic PRNG for pairing draws.

The seeded random strategy must remain reproducible for persisted seeds across
Python releases. CPython only guarantees that the raw ``random()`` sequence is
compatible across versions, not higher-level helpers such as ``shuffle`` or
``randrange``, so this module pins its own small algorithm instead of using the
``random`` module.

Algorithm specification (version 1, paired with seeded_random strategy 1):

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
* Shuffling is an in-place Fisher-Yates shuffle from the last index down to
  index 1, drawing ``j`` from ``[0, i + 1)`` for each position ``i``.
"""

MASK_64 = (1 << 64) - 1
_GAMMA = 0x9E3779B97F4A7C15
_MIX_1 = 0xBF58476D1CE4E5B9
_MIX_2 = 0x94D049BB133111EB


class SplitMix64:
    """Small deterministic SplitMix64 PRNG with bounded sampling and shuffle."""

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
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

        if bound <= 0:
            raise ValueError("bound must be positive")
        if bound == 1:
            return 0
        mask = (1 << (bound - 1).bit_length()) - 1
        while True:
            candidate = self.next_u64() & mask
            if candidate < bound:
                return candidate

    def shuffle[T](self, items: list[T]) -> None:
        """Shuffle ``items`` in place with Fisher-Yates using this stream."""

        for index in range(len(items) - 1, 0, -1):
            swap_index = self.random_below(index + 1)
            items[index], items[swap_index] = items[swap_index], items[index]
